"""Runs the tests of an addon once per mutant, for 'jsa mutation'. Not imported by jsa: the python of a profile runs it
(its Odoo must be importable: PYTHONPATH), with the copy of the addon holding the mutants installed in the database.
    python mutation_driver.py <arguments.json>
arguments: db, addons_path, data_dir, module, mutants (mutants.json), slice [i, n] (one mutant in n, from the i-th),
aside (the tests not run at all), log (Odoo's log file), out (the results). Linux only (fork).

Odoo is loaded once. The tests of the addon run twice as they are (the reference): a test failing in either run is left
out (failing, or flaky); each test records which mutants its code reached (jsa_mutant_switch.REC), its class setup too.
Then, for each mutant, a copy of this process (fork) runs only the tests that reach it, the mutant active: some test
fails = the mutant is killed (the tests noticed), none = it survived. The database is never changed: Odoo's tests roll
back what they do, and each copy ends with its process. The web tests (HttpCase: tours in a browser, pages) get Odoo's
web server in their copy; being long, they only run for a mutant that the other tests do not notice.
Progress on stdout, one line per mutant: "JSA <index> <status>".
"""
import json
import os
import pickle
import select
import signal
import sys
import threading
import time
import traceback

import jsa_mutant_switch as switch


def main(arguments_file):
    args = json.load(open(arguments_file))

    def stop(*_):  # once: the copy running a test, and its browser, are stopped on the way out (in_child)
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_IGN)
        sys.exit(1)

    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C: jsa gets it too, and stops this process with a SIGTERM
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)  # the terminal was closed
    import odoo
    from odoo.tools import config
    config.parse_config(["-d", args["db"], "--addons-path", args["addons_path"], "--data-dir", args["data_dir"],
                         "--test-tags", f"/{args['module']}", "--logfile", args["log"], "--log-level", "info",
                         "--http-interface", "127.0.0.1", "--http-port", "0"])  # 0: a free port, see web_server
    from odoo import SUPERUSER_ID, api, http, sql_db
    from odoo.modules import module as odoo_module
    from odoo.service import server
    from odoo.tests import loader
    from odoo.tests.common import HttpCase
    from odoo.tests.result import OdooTestResult
    from odoo.tests.suite import OdooSuite
    try:
        from odoo.orm.registry import Registry  # Odoo 19
    except ImportError:
        from odoo.modules.registry import Registry

    class Result(OdooTestResult):
        """The tests that failed (without `record`, the first one ends the run: enough to say that the tests notice
        the mutant), those skipped, and (record) the mutants each test reached, and each class setup."""
        def __init__(self, record):
            super().__init__()
            self.record, self.failed, self.skips = record, set(), {}
            self.reached, self.setup, self.times = {}, {}, {}

        def startTest(self, test):
            super().startTest(test)
            if self.record:
                switch.REC = set()
            self.started = time.time()

        def stopTest(self, test):
            super().stopTest(test)
            self.times[test.id()] = time.time() - self.started
            if self.record:
                self.reached[test.id()] = recorded()

        def addError(self, test, err):
            super().addError(test, err)
            self.noticed(test)

        def addFailure(self, test, err):
            super().addFailure(test, err)
            self.noticed(test)

        def noticed(self, test):
            self.failed.add(test_id(test))
            self.shouldStop = not self.record

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            if not hasattr(test, "test_case"):  # a subTest skipped: its test runs
                self.skips[test_id(test)] = str(reason)

    set_up = OdooSuite._handleClassSetUp

    def handle_class_setup(self, test, result):
        if getattr(result, "record", False) and result._previousTestClass is not type(test):
            switch.REC = set()
            set_up(self, test, result)
            result.setup[class_id(type(test))] = recorded()
        else:
            set_up(self, test, result)

    OdooSuite._handleClassSetUp = handle_class_setup

    def tests():
        return [t for position in ("at_install", "post_install") for t in loader.make_suite([args["module"]], position)
                if t.id() not in aside]

    def web_server():
        """Odoo's web server in this copy, on a free port (several copies run at the same time)."""
        server.server = server.ThreadedServer(http.root)
        server.server.http_spawn()
        deadline = time.time() + 30
        while server.server.httpd is None:
            if time.time() > deadline:
                raise RuntimeError("Odoo's web server did not start")
            time.sleep(0.01)
        config["http_port"] = server.server.httpd.server_port  # where the tests of Odoo 17 read it

    def assets():
        """The JS and CSS bundles made once and saved, like Odoo does before its tests: else every copy makes them
        again (20 s), since nothing it writes is kept."""
        with Registry(args["db"]).cursor() as cr:
            api.Environment(cr, SUPERUSER_ID, {})["ir.qweb"]._pregenerate_assets_bundles()

    def run(chosen, record=False):
        odoo_module.current_test = True
        result = Result(record)
        OdooSuite(chosen)(result)
        odoo_module.current_test = False
        return result

    aside = set(args["aside"])
    threading.current_thread().dbname = args["db"]
    # while loading, Odoo imports the tests of every addon installed and runs those of this one: only its own count here,
    # run below (a test added in an addon it depends on must change nothing: codebase.code_of)
    find_tests, loader.get_test_modules = loader.get_test_modules, lambda module: []
    Registry(args["db"])  # loaded once: each copy (fork) has it
    loader.get_test_modules = find_tests
    web = {t.id() for t in tests() if isinstance(t, HttpCase)}
    if web:
        in_child(assets, 600, sql_db)

    def reference():
        if web:
            web_server()
        result = run(tests(), record=True)
        return {"failed": sorted(result.failed), "skips": result.skips, "reached": result.reached,
                "setup": result.setup, "times": result.times}

    started = time.time()
    status, first = in_child(reference, 3600, sql_db)
    if status != "ok":
        raise SystemExit(f"the tests of {args['module']} could not run: {first}")
    status, second = in_child(reference, 3600, sql_db)
    second = second if status == "ok" else first
    flaky = set(first["failed"]) ^ set(second["failed"])
    left_out = set(first["failed"]) | flaky
    skips = {**first["skips"], **second["skips"]}  # {test or class: why}: nothing it could notice
    why_skipped = lambda t: skips.get(t.id(), skips.get(f"class:{class_id(type(t))}"))
    usable = [t for t in tests() if t.id() not in left_out and f"class:{class_id(type(t))}" not in left_out
              and why_skipped(t) is None]
    reference_seconds = (time.time() - started) / 2

    results = []
    for mutant in json.load(open(args["mutants"]))[args["slice"][0]::args["slice"][1]]:
        k = mutant["index"]
        chosen = [t.id() for t in usable if k in first["reached"].get(t.id(), ())
                  or k in first["setup"].get(class_id(type(t)), ())]
        if not chosen:
            results.append({"index": k, "status": "not reached", "killers": [], "tests": []})
            print(f"JSA {k} not reached", flush=True)
            continue

        def one():
            Registry(args["db"]).clear_all_caches()  # nothing the original code put in a cache is reused
            if names & web:
                web_server()
            switch.ACTIVE = k
            return sorted(run([t for t in tests() if t.id() in names]).failed)

        began = time.time()
        for names in (set(chosen) - web, set(chosen) & web):  # the web tests last: only when the others notice nothing
            if not names:
                continue
            status, failed = in_child(one, 10 + 3 * sum(first["times"].get(name, 1) for name in names), sql_db)
            classes = {f"class:{name.rsplit('.', 1)[0]}" for name in names}
            killers = [name for name in failed if name in names or name in classes] if status == "ok" else []
            verdict = "killed" if killers or status != "ok" else "survived"
            if verdict == "killed":
                break
        results.append({"index": k, "status": verdict, "killers": killers, "tests": chosen,
                        "why": None if status == "ok" else status, "seconds": round(time.time() - began, 2)})
        print(f"JSA {k} {verdict}", flush=True)

    json.dump({"tests": [t.id() for t in tests()], "web": sorted(web), "left_out": sorted(left_out),
               "flaky": sorted(flaky), "skipped": {t.id(): why_skipped(t) for t in tests() if why_skipped(t) is not None},
               "reached": {t.id(): sorted({k for ran in (first, second) for k in (
                   *ran["reached"].get(t.id(), ()), *ran["setup"].get(class_id(type(t)), ()))}) for t in usable},
               "reference_seconds": round(reference_seconds, 1), "mutants": results}, open(args["out"], "w"), indent=1)


def recorded():
    """The mutants reached since switch.REC was set. A web request may still be running: it no longer adds to them."""
    reached, switch.REC = switch.REC, None
    return sorted(reached)


def test_id(test):
    test = getattr(test, "test_case", test)  # a subTest
    name = test.id()
    if name.startswith(("setUpClass (", "tearDownClass (")):  # a class that failed: "setUpClass (module.Class)"
        return "class:" + name.split("(", 1)[1].rstrip(")")
    return name


def class_id(cls):
    return f"{cls.__module__}.{cls.__qualname__}"


def in_child(function, timeout, sql_db):
    """function() in a copy of this process (fork): ('ok', what it gave) | ('crash', why) | ('timeout', None). The
    copy opens its own connections to the database (those of this process are closed first). It has its own process
    group: what it started (a browser) is stopped with it, also when this process is stopped."""
    sql_db.close_all()
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            data = pickle.dumps(("ok", function()))
        except BaseException:
            data = pickle.dumps(("crash", traceback.format_exc()[-1000:]))
        with os.fdopen(write, "wb") as f:
            f.write(data)
        os._exit(0)
    chunks, deadline = [], time.time() + timeout
    try:
        os.setpgid(pid, pid)
        os.close(write)
        while True:
            left = deadline - time.time()
            if left <= 0 or not select.select([read], [], [], left)[0]:
                return "timeout", None
            chunk = os.read(read, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(read)
    return pickle.loads(b"".join(chunks)) if chunks else ("crash", "the copy of Odoo died")


if __name__ == "__main__":
    main(sys.argv[1])
