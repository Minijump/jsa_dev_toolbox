"""jsa mutation: what the tests of an addon run without checking it.

jsa changes the code of the addon one small change at a time (a mutant: `>` becomes `<=`, a call is removed, ...; see
mutants.py) and runs the tests that reach that code (mutation_driver.py): a change that no test notices (a mutant that
survives) is behaviour the tests run but do not check, what coverage cannot see.

How (the prototype measured it: 2 to 3 minutes for an addon of 800 lines, 4 workers):
1. the mutants are compiled into a copy of the addon (each one off until switched on), by the python of the profile;
2. a database with the addon's dependencies (with demo data), copied (seconds), the copy of the addon installed in it
   (recording which mutants installing it runs);
3. N workers, each with its own copy of that database (parallel tests in one database could wait on each other's
   locks), each loading Odoo once, then one copy of itself (fork) per mutant: Linux only (WSL). The tours and the
   tests of pages run last, for the mutants that the other tests do not notice (they need Chrome: jsa doctor);
4. a mutant that survived but whose code also runs while installing is checked again by a real install with that
   mutant on (the values Odoo computed while installing, e.g. on demo data, were computed by the original code: a test
   reading them might have noticed): slower, but few.
Results in codebase_analysis/mutation/<addon>.json, shown by the report of 'jsa structure' (made again at the end).
An addon whose code (and that of its custom dependencies), Odoo and rules did not change keeps its results (--force).

--only: the changes of one file, class, function or id, shown in the terminal, nothing saved. Finding which tests run a
function takes a run of all of them, most of the time of a big addon. So a complete run keeps it in its result
('reach'), used by --only as long as nothing but test files changed since (not_concerned), else every test runs.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer

from ..core import config, odoo, ui
from ..core.addons import (IGNORED_FILES, DependencyGraph, files_digest, find_addons, only_addons, read_manifests,
                           standard_depends)
from ..core.pg import copy_database, createdb, drop_database
from . import codebase, mutants, report, report_html, security

MUTANTS_SCRIPT = Path(__file__).with_name("mutants.py")
DRIVER = Path(__file__).with_name("mutation_driver.py")
# the scripts run by the python of the profile, through runpy: run directly, their folder would come first in
# sys.path, and jsa's bisect.py / coverage.py would hide Python's and coverage's modules inside Odoo
RUN = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
SWITCH = '''"""Which mutant is active (jsa mutation), which mutants the running test reached."""
import atexit, json, os

ACTIVE = int(os.environ.get("JSA_MUTANT", "0"))  # a real install with a mutant on (to check a survivor again)
REC = None
_INSTALL = os.environ.get("JSA_MUT_INSTALL_REC")  # the mutants that installing the addon runs
if _INSTALL:
    REC = set()
    atexit.register(lambda: json.dump(sorted(REC or ()), open(_INSTALL, "w")))


def m(k):
    reached = REC  # read once: a web request runs in another thread than the test that ends
    if reached is not None:
        reached.add(k)
    return ACTIVE == k
'''
KEYS = ('addons', 'skip')


def results_dir() -> Path:
    return config.ANALYSIS_DIR / "mutation"


def settings(conf: dict) -> dict:
    """[mutation] of config.toml: addons (measured when none is given), skip (method name globs left out)."""
    def refuse(why: str):
        typer.echo(f"❌ config.toml: [mutation] {why}")
        raise typer.Exit(code=1)

    section = conf.get('mutation', {})
    if not isinstance(section, dict):
        refuse("must be a table")
    unknown = sorted(set(section) - set(KEYS))
    if unknown:
        refuse(f"has the key(s) {', '.join(unknown)}, which do not exist (misspelled?): use {', '.join(KEYS)}")
    for key in KEYS:
        value = section.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            refuse(f"{key} must be a list of names, e.g. {key} = [\"my_addon\"]")
    return {key: section.get(key, []) for key in KEYS}


def fingerprint(name: str, own: dict[str, str], graph: DependencyGraph, version: str, skip: list[str]) -> str:
    """Changes when the addon, a custom addon it depends on, Odoo (`version`), the rules of the mutants or `skip` change.
    own: the files_digest of each custom addon."""
    parts = [own[dep] for dep in sorted(graph.closure([name]) & own.keys())]
    parts += [version, str(mutants.RULES_VERSION), json.dumps(sorted(skip))]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


# what a result was measured with, kept in it (facts): why it is out of date
WHY = {'rules': codebase.RULES_CHANGED, 'skip': "[mutation] skip of config.toml changed since",
       'odoo_commit': codebase.ODOO_CHANGED}


def out_of_date(result: dict, key: str, facts: dict) -> list[str]:
    """Why the last result of an addon cannot be kept, [] when it can: its fingerprint is `key`, or only the tests of the
    addons it depends on changed since (codebase.code_of)."""
    if not result:
        return [codebase.NEVER]
    if result.get('browser_tests'):  # jsa 0.54 or older
        return ["their tours were not run by the jsa of that time"]
    if result.get('fingerprint') == key:
        return []
    found = [why for fact, why in WHY.items() if fact in result and result[fact] != facts[fact]]
    if 'code' in result and (why := report.code_changed({**result, 'fingerprint': result['code']},
                                                        {**facts, 'fingerprint': facts['code']})):
        found.append(why)
    if not found and not all(fact in result for fact in WHY):
        return ["measured by an older jsa, and something changed since (their code, Odoo, or jsa itself)"]
    return found


def load(name: str) -> dict:
    try:
        return json.loads((results_dir() / f"{name}.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def mark_new(mutants: list[dict], previous: dict):
    """The changes no test notices now but did in the previous measure of the addon: 'new' (the report tags them).
    None on a first measure: nothing to compare with."""
    if previous.get('mutants'):
        before = {m['id'] for m in previous['mutants'] if m.get('status') == 'survived'}
        for mutant in mutants:
            if mutant.get('status') == 'survived' and mutant['id'] not in before:
                mutant['new'] = True


class Addons:
    """The custom addons of some folders (the user's checkout, or a commit: jsa backfill --mutation), and what decides
    that the result of one still holds (`key`)."""

    def __init__(self, roots: list[Path], profile: dict, skip: list[str], warn: bool = True):
        found = find_addons(roots)
        manifests = read_manifests(found, warn=warn)
        self.profile, self.skip = profile, skip
        self.paths = {a.name: a for a in found if a.name in manifests}
        self.installable = [name for name in sorted(manifests) if manifests[name].get('installable', True)]
        self.graph = DependencyGraph({**standard_depends(profile), **{n: m.get('depends', []) for n, m in manifests.items()}},
                                     custom=self.paths)
        self.own = {name: files_digest(path) for name, path in self.paths.items()}
        self.version = odoo.source_version(profile)

    def key(self, name: str) -> str:
        return fingerprint(name, self.own, self.graph, self.version, self.skip)


def default_workers() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def test_tags(module: str, tests: list[str]) -> str:
    """--test-tags of some tests: odoo.addons.m.tests.test_x.TestX.test_a -> /m:TestX.test_a."""
    return ",".join(f"/{module}:{'.'.join(name.split('.')[-2:])}" for name in tests)


def python_script(profile: dict, script: Path, *args: str, env: dict, cwd: Path, **kw) -> subprocess.Popen:
    return subprocess.Popen([profile['python'], "-c", RUN, str(script), *args], env=env, cwd=cwd, **kw)


# ---------- --only ----------

ONLY_PER_WORKER = 25  # each worker runs the tests twice before its first mutant: not worth it for a few


def picked(found: list[dict], addon: str, only: list[str]) -> list[dict]:
    """The mutants of some files, classes, functions or ids, named like -v lists them (a method without its class too)."""
    def is_in(mutant: dict, where: str) -> bool:
        return (where == mutant['id'] or f".{where}." in f".{mutant['function']}."
                or f"/{mutant['file']}".endswith(f"/{where}") or f"/{where}".endswith(f"/{addon}/{mutant['file']}"))
    return [m for m in found if any(is_in(m, where) for where in only)]


def function_of(mutant: dict) -> str:
    return f"{mutant['file']} {mutant['function']}"


def measured_on(name: str, addons: dict[str, Path], graph: DependencyGraph, profile: dict, skip: list[str]) -> dict:
    """What decides which functions the tests of an addon run: 'files', its test files, and 'code', all the rest."""
    others = sorted(graph.closure([name]) & addons.keys() - {name})
    code = [files_digest(addons[name], but="tests"), *(files_digest(addons[other]) for other in others),
            odoo.source_version(profile), str(mutants.RULES_VERSION), json.dumps(sorted(skip))]
    files = [f for f in sorted((addons[name] / "tests").rglob("*")) if f.is_file() and not IGNORED_FILES & {f.suffix, *f.parts}]
    return {'code': hashlib.sha256("\n".join(code).encode()).hexdigest(),
            'files': {f.relative_to(addons[name]).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}}


def changed_test_files(addon: Path, before: dict[str, str], now: dict[str, str]) -> Optional[set[str]]:
    """The test files changed. None when the tests of the other files may be concerned: a file that is not a test_*.py
    changed (common.py, data), or one that another file names (it uses its classes)."""
    changed = {file for file in before.keys() | now.keys() if before.get(file) != now.get(file)}
    texts = {file: (addon / file).read_text(encoding="utf-8", errors="replace") for file in now if file.endswith(".py")}
    for file in changed:
        path = Path(file)
        if path.name == "__init__.py":  # a new test file is imported there
            if not all(re.match(r"\s*(#|from |import |$)", line) for line in texts.get(file, "").splitlines()):
                return None
        elif not (path.name.startswith("test_") and path.suffix == ".py") or any(
                re.search(rf"\b{re.escape(path.stem)}\b", text) for other, text in texts.items()
                if other != file and not other.endswith("__init__.py")):
            return None
    return changed


def not_concerned(name: str, addon: Path, previous: dict, now: dict, functions: set[str]) -> tuple[list[str], str]:
    """The tests that need not run for these functions: they did not run them in the last complete measure, and nothing
    changed since but other test files. ([], why) when that cannot be said: every test runs."""
    known = previous.get('reach')
    if not known:
        return [], ("the last complete run was made by an older jsa ('jsa mutation " + name + " --force' once makes "
                    "--only faster)" if previous else "no complete 'jsa mutation' of it yet")
    if known['code'] != now['code']:
        return [], "its code, an addon it depends on, Odoo or jsa changed since the last complete run"
    changed = changed_test_files(addon, known['files'], now['files'])
    if changed is None:
        return [], "a file that its tests share changed since the last complete run"
    modules = tuple(f"odoo.addons.{name}.{file.removesuffix('.py').replace('/', '.')}." for file in changed)
    wanted = {str(i) for i, function in enumerate(known['functions']) if function in functions}
    return [test for test, ran in known['tests'].items() if not wanted & set(ran.split()) and not test.startswith(modules)], ""


def reach(found: list[dict], ran: dict, measured: dict) -> dict:
    """Kept with a complete measure, for not_concerned: the functions each test runs (their ranks in 'functions'). Not
    the tests that failed or were skipped: they may run more the next time."""
    functions = sorted({function_of(m) for m in found})
    rank = {m['index']: functions.index(function_of(m)) for m in found}
    return {**measured, 'functions': functions, 'web': ran['web'],
            'tests': {test: " ".join(map(str, sorted({rank[k] for k in reached}))) for test, reached in ran['reached'].items()}}


# ---------- one addon ----------

def measure(name: str, addons: dict[str, Path], graph: DependencyGraph, profile: dict, skip: list[str], workers: int,
            time_limit: float, logs: Optional[Path] = None, only: Optional[list[str]] = None,
            previous: Optional[dict] = None) -> Optional[dict]:
    """The mutants of an addon, run. None when it could not be measured (said why); when it cannot be installed (said
    too), its mutants, reached by no test, and 'not_installed'. `logs`: the folder of Odoo's logs. `only`: see picked;
    `previous`: the last complete measure, which says the tests to run then."""
    started = time.monotonic()
    measured, aside = measured_on(name, addons, graph, profile, skip), []
    logs = logs or results_dir()
    log, tests_log = logs / f"{name}_odoo.log", logs / f"{name}_tests.log"  # the second: the workers' (all of them)
    logs.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")
    tests_log.write_text("", encoding="utf-8")
    prefix = f"{profile['db_prefix']}_mut_{uuid.uuid4().hex[:6]}"
    databases = []
    # a short name: Chrome puts a socket in a folder of it, whose path is limited to 107 characters
    with tempfile.TemporaryDirectory(prefix="jsa_", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        data_dir, copies, switch = tmp / "data", tmp / "addons", tmp / "switch"
        copies.mkdir()
        switch.mkdir()
        (switch / "jsa_mutant_switch.py").write_text(SWITCH, encoding="utf-8")
        env = config.odoo_env(profile)
        env['PYTHONPATH'] = f"{env['PYTHONPATH']}:{switch}"
        made = python_script(profile, MUTANTS_SCRIPT, str(addons[name]), str(copies), json.dumps(skip), env=env, cwd=tmp,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = made.communicate()
        if made.returncode != 0:
            typer.echo(f"❌ {name}: its mutants could not be made: {err.strip()[-500:]}")
            return None
        for line in err.splitlines():
            typer.echo(f"⚠️ {name}: {line}")
        found = json.loads((copies / "mutants.json").read_text(encoding="utf-8"))
        if only:
            found = picked(found, name, only)
            if not found:
                typer.echo(f"❌ {name}: nothing to change in {', '.join(only)} (a file, a class, a function or an id, as "
                           f"'jsa mutation {name} -v' lists them, e.g. models/order.py, SaleOrder, SaleOrder.action_confirm)")
                return None
            (copies / "mutants.json").write_text(json.dumps(found), encoding="utf-8")
            workers = min(workers, 1 + len(found) // ONLY_PER_WORKER)
            aside, why = not_concerned(name, addons[name], previous or {}, measured, {function_of(m) for m in found})
        typer.echo(f"🧬 {name}: {len(found)} mutants")
        if only:
            typer.echo("   🧪 Tests: " + (f"all of them, {why}" if why else "those that run this code, and those of the "
                                          "test files changed since the last complete run"))
        if not found:  # nothing to run: no Odoo, no test
            return {'mutants': [], 'tests': 0, 'seconds': round(time.monotonic() - started)}
        # the copy of the addon first in the addons path: Odoo takes it instead of the original
        mutated = {**profile, 'addons_paths': [str(copies), *profile['addons_paths']]}
        demo = odoo.demo_arguments(profile, True)
        db = lambda label: databases.append(f"{prefix}_{label}"[:63]) or databases[-1]
        not_installed = {'not_installed': True, 'mutants': [{**m, 'status': 'not reached'} for m in found]}
        try:
            deps_db = db("deps")
            createdb(deps_db)
            dependencies = sorted(graph.dependencies(name))
            info = odoo.install(only_addons(profile, graph.custom, dependencies, tmp / "only"), deps_db, dependencies,
                                data_dir, log, f"{name}: dependencies", odoo_args=demo, time_limit=time_limit)
            if info.failed:
                typer.echo(f"❌ {name}: its dependencies do not install ({info.culprit or 'see ' + str(log)})")
                return not_installed
            addon_db = db("addon")
            copy_database(deps_db, addon_db, data_dir)
            installed = tmp / "install_reached.json"
            info = odoo.install(mutated, addon_db, [name], data_dir, log, f"{name}: with its mutants", odoo_args=demo,
                                time_limit=time_limit, extra_env={'PYTHONPATH': env['PYTHONPATH'],
                                                                  'JSA_MUT_INSTALL_REC': str(installed)})
            if info.failed:
                typer.echo(f"❌ {name} does not install ({info.culprit or 'see ' + str(log)})")
                return not_installed
            at_install = set(json.loads(installed.read_text())) if installed.exists() else set()
            worker_dbs = []
            for i in range(workers):
                worker_dbs.append(db(f"w{i}"))
                copy_database(addon_db, worker_dbs[-1], data_dir)
            ran = run_workers(name, profile, mutated, worker_dbs, data_dir, tmp, copies / "mutants.json", env, len(found),
                              tests_log, aside)
            if ran is None:
                return None
            outcome = {m['index']: m for part in ran for m in part['mutants']}
            for mutant in found:
                mutant.update({k: v for k, v in outcome.get(mutant['index'], {'status': 'not reached'}).items()
                               if k in ('status', 'killers', 'tests')})
                mutant['install'] = mutant['index'] in at_install
            left_out = {*ran[0]['left_out'], *ran[0]['skipped'], *ran[0]['web']}
            every_test = [t for t in ran[0]['tests'] if t not in left_out
                          and f"class:{t.rsplit('.', 1)[0]}" not in left_out]
            # the tests left aside did not notice then the survivors of the last complete run: no need of them for those
            survived = {m['id'] for m in previous['mutants'] if m['status'] == 'survived'} if aside else set()
            others = [t for t in aside if t not in previous['reach']['web']] if aside else []
            check_again(name, [m for m in found if m['status'] == 'survived' and m['install']],
                        lambda mutant: every_test if mutant['id'] in survived else every_test + others, mutated,
                        deps_db, data_dir, log, demo, env, time_limit, db)
        finally:
            for name_db in databases:
                drop_database(name_db, data_dir, check=False)
    first = ran[0]
    return {'mutants': [{k: v for k, v in m.items() if k not in ('index', 'tests')} | {'killers': short_names(m.get('killers'))}
                        for m in found],
            'tests': len(first['tests']), 'left_out': short_names(first['left_out']), 'flaky': short_names(first['flaky']),
            'skipped': dict(zip(short_names(first['skipped']), first['skipped'].values())),
            'seconds': round(time.monotonic() - started),
            # nothing kept when a file was edited during the run
            **({'reach': reach(found, first, measured)}
               if not only and measured == measured_on(name, addons, graph, profile, skip) else {})}


def short_names(tests) -> list[str]:
    """odoo.addons.m.tests.test_x.TestX.test_a -> TestX.test_a; class:...TestX -> TestX"""
    return [".".join(name.removeprefix("class:").split(".")[-2:]) if not name.startswith("class:")
            else name.split(".")[-1] for name in tests or []]


def run_workers(name, profile, mutated, worker_dbs, data_dir, tmp, mutants_file, env, total, log,
                aside=()) -> Optional[list[dict]]:
    """The drivers, one per worker database, each its share of the mutants; their progress on one line (of the board
    when there is one: jsa backfill)."""
    board = ui.Board.shown
    done = {'killed': 0, 'survived': 0, 'not reached': 0}
    lock, status, started = threading.Lock(), ui.StatusLine(interval=30), time.monotonic()
    procs, outs = [], []
    for i, worker_db in enumerate(worker_dbs):
        arguments, out = tmp / f"driver_{i}.json", tmp / f"results_{i}.json"
        arguments.write_text(json.dumps({
            'db': worker_db, 'addons_path': ",".join(mutated['addons_paths']), 'data_dir': str(data_dir), 'module': name,
            'mutants': str(mutants_file), 'slice': [i, len(worker_dbs)], 'aside': list(aside), 'log': str(log),
            'out': str(out)}), encoding="utf-8")
        # TMPDIR: what the browsers of the tours write goes with the temporary folder
        procs.append(python_script(profile, DRIVER, str(arguments), env={**env, 'TMPDIR': str(tmp)}, cwd=tmp,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"))
        outs.append(out)
    tails = [[] for _ in procs]

    def follow(i, proc):
        for line in proc.stdout:
            if line.startswith("JSA "):
                with lock:
                    verdict = line.split(" ", 2)[2].strip()
                    done[verdict] = done.get(verdict, 0) + 1
                    count = sum(done.values())
                    left = (time.monotonic() - started) / count * (total - count)
                    text = (f"{name}: {count}/{total} mutants, {done['killed']} killed, {done['survived']} survived, "
                            f"≈ {ui.duration(left)} left")
                    if board:
                        board.set('mutation', f"   {text}")
                    else:
                        status.update(text, key=count * 10 // max(total, 1))
            else:
                tails[i] = (tails[i] + [line.rstrip()])[-15:]

    threads = [threading.Thread(target=follow, args=(i, p), daemon=True) for i, p in enumerate(procs)]
    for t in threads:
        t.start()
    try:
        for p in procs:
            p.wait()
        for t in threads:
            t.join(5)
    finally:
        for p in procs:
            if p.poll() is None:  # Ctrl-C
                p.terminate()  # it stops its copy of Odoo running a test, and the browser of that one
        for p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        status.done()
        if board:
            board.remove('mutation')
    if any(p.returncode != 0 or not out.exists() for p, out in zip(procs, outs)):
        failing = next(i for i, (p, out) in enumerate(zip(procs, outs)) if p.returncode != 0 or not out.exists())
        typer.echo(f"❌ {name}: the tests could not run with the mutants:\n" + "\n".join(tails[failing][-10:]))
        return None
    return [json.loads(out.read_text(encoding="utf-8")) for out in outs]


def check_again(name, survivors, tests_for, mutated, deps_db, data_dir, log, demo, env, time_limit, db):
    """A survivor whose code also runs while installing: installed for real with its mutant on, and every test of the
    addon run (tests_for(mutant); not only those reaching its code: a test reading a value computed while installing notices it without
    running that code; except those left out or skipped, and the web tests: a minute more for each survivor). One
    fails: the tests notice it, killed."""
    for number, mutant in enumerate(survivors, 1):
        typer.echo(f"   🔁 {name}: survivor {number}/{len(survivors)} also runs while installing, checked by a real "
                   f"install ({mutant['file']}:{mutant['line']})")
        check_db = db(f"c{mutant['index']}")
        copy_database(deps_db, check_db, data_dir)
        info = odoo.install(mutated, check_db, [name], data_dir, log, f"{name}: mutant {mutant['index']} installed",
                            odoo_args=demo + ["--test-enable", "--test-tags", test_tags(name, tests_for(mutant))],
                            time_limit=time_limit, extra_env={'PYTHONPATH': env['PYTHONPATH'], 'JSA_MUTANT': str(mutant['index'])})
        if info.failed or info.failed_tests.get(name):
            mutant.update(status='killed', killers=info.failed_tests.get(name) or ['(the install failed)'])
        mutant['checked'] = True
        drop_database(check_db, data_dir, check=False)


# ---------- command ----------

NOTHING_TO_CHANGE = "nothing to change in its code (jsa only changes the code inside functions)"


def require_linux():
    if not sys.platform.startswith("linux"):
        typer.echo("❌ jsa mutation runs on Linux only (it copies the running Odoo: fork): run it in WSL")
        raise typer.Exit(code=1)


def addons_of(conf: dict, names: Optional[list[str]] = None) -> list[str]:
    """The addons of a run: those named, else [mutation] addons of config.toml, else every installable addon (said).
    Those up to date are left out later (measure_addons)."""
    if names:
        return list(dict.fromkeys(names))
    if listed := list(dict.fromkeys(settings(conf)['addons'])):
        typer.echo("🧬 No addon named: those of [mutation] addons in config.toml")
        return listed
    manifests = read_manifests(find_addons(config.addons_roots(conf)), warn=False)
    names = [name for name in sorted(manifests) if manifests[name].get('installable', True)]
    if not names:
        typer.echo("❌ No installable addon in the folders of [codebase] addons_roots")
        raise typer.Exit(code=1)
    typer.echo("🧬 No addon named, no [mutation] addons in config.toml: every addon")
    return names


def mutation(
    names: Optional[list[str]] = typer.Argument(None, metavar="[ADDON]...", help="The addons to measure (default: "
                                                "\\[mutation] addons of config.toml, else every addon)"),  # \\[: not markup
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="Profile key from config.toml \\[profiles] "
                                          "(by default: the only one running the Odoo version of your addons)"),
    workers: int = typer.Option(0, "--workers", "-w", help="Tests run in parallel (default: half the processors, 4 at "
                                "most); each one is an Odoo with its own database"),
    force: bool = typer.Option(False, "--force", "-f", help="Also measure the addons whose last result is up to date"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="List here the changes no test notices (also those of "
                                 "an addon that did not change, from its last measure), then the summary"),
    only: Optional[list[str]] = typer.Option(None, "--only", metavar="WHERE", help="With one addon: only the changes of a "
                                             "file, a class, a function or an id, as -v lists them (models/order.py, "
                                             "SaleOrder, SaleOrder.action_confirm...), e.g. to check a new test. Shown "
                                             "here, not saved: the report does not change. Can be repeated"),
    changed: bool = typer.Option(False, "--changed", help="Only measure the addons whose own code changed (or never "
                                 "measured): those that depend on them keep their last result, marked ≈ in the report"),
):
    """Find what the tests of your addons run without checking it (mutation testing): each small change of their
    code that no test notices is listed in the report. Only the addons never measured or out of date are measured, each
    result saved as soon as it is there: a long run can be stopped (Ctrl-C) and continued later. Linux only (WSL)."""
    require_linux()
    if only and len(names or []) != 1:
        typer.echo("❌ --only needs one addon: jsa mutation my_addon --only SaleOrder.action_confirm")
        raise typer.Exit(code=1)
    if changed and (force or only):
        typer.echo("❌ --changed goes neither with --force nor with --only.")
        raise typer.Exit(code=1)
    conf = config.load_config()
    names = addons_of(conf, names)
    profile = profile or codebase.profile_of_addons(conf, config.addons_roots(conf))
    if only:
        return measure_only(conf, names[0], profile, only, workers, force)
    failed = measure_addons(conf, names, profile, workers, force, verbose, changed)
    codebase.analyse(conf, config.addons_roots(conf), config.ANALYSIS_DIR, overview=False)  # mutation lines only
    typer.echo(f"✅ Report updated, with the changes not noticed: {config.ANALYSIS_DIR / report.REPORT_FILE} "
               "(open it with: jsa report)")
    if failed:
        raise typer.Exit(code=1)


def measure_only(conf: dict, name: str, profile: str, only: list[str], workers: int = 0, force: bool = False):
    """--only: a part of an addon, shown and not saved. `force`: every test runs, whatever the last complete run says."""
    reviewed = security.load_reviewed(config.REVIEWED_FILE, 'mutation')
    odoo_profile, skip = config.load_profile(profile, conf), settings(conf)['skip']
    addons = Addons(config.addons_roots(conf), odoo_profile, skip)
    known_or_exit([name], addons.paths)
    result = measure(name, addons.paths, addons.graph, odoo_profile, skip, workers or default_workers(),
                     codebase.test_timeout(conf, warn=True), only=only, previous={} if force else load(name))
    if result is None or result.get('not_installed'):
        raise typer.Exit(code=1)
    show_result(f"{name}, {', '.join(only)}", result, reviewed, verbose=True)


def known_or_exit(names: list[str], addons: dict[str, Path]):
    unknown = [n for n in names if n not in addons]
    if unknown:
        typer.echo(f"❌ Not a custom addon of [codebase] addons_roots: {', '.join(unknown)}")
        raise typer.Exit(code=1)


def measure_addons(conf: dict, names: list[str], profile: str, workers: int = 0, force: bool = False,
                   verbose: bool = False, changed_only: bool = False) -> list[str]:
    """Mutation testing of the addons `names` with the profile named `profile` (those up to date kept, unless `force`;
    `changed_only`: also those that did not change themselves; what is measured and why said first); no report (the
    caller makes it). `verbose`: the changes no test notices listed before the summary of each addon; the summaries
    again at the end when there are several. Returns the addons that could not be measured."""
    reviewed = security.load_reviewed(config.REVIEWED_FILE, 'mutation')  # a mistake there stops before anything runs
    summaries = []
    chosen = settings(conf)
    odoo_profile = config.load_profile(profile, conf)
    all_addons = Addons(config.addons_roots(conf), odoo_profile, chosen['skip'])
    addons, graph, own, version = all_addons.paths, all_addons.graph, all_addons.own, all_addons.version
    known_or_exit(names, addons)
    workers = workers or default_workers()
    time_limit = codebase.test_timeout(conf, warn=True)
    code = codebase.code_of(addons, graph, own)  # the report says when the code changed since a result
    facts = {name: {'code': code[name]['fingerprint'], 'own': code[name]['own'], 'needs': code[name]['needs'],
                    'odoo_commit': version, 'rules': mutants.RULES_VERSION, 'skip': sorted(chosen['skip'])}
             for name in names}
    keys = {name: all_addons.key(name) for name in names}
    why, left = codebase.to_run({name: out_of_date(load(name), keys[name], facts[name]) for name in names}, changed_only,
                                f"{codebase.FORCED} (--force)" if force else None)
    codebase.say_what_runs("🧬", "Mutation testing", names, why, left)
    failed, rank = [], 0
    for name in names:
        previous = load(name)
        if name not in why:
            current = {'fingerprint': keys[name], **facts[name]}
            if name not in left and any(previous.get(fact) != value for fact, value in current.items()):
                # by an older jsa: not recorded; or only the tests of an addon it depends on changed: the result holds
                (results_dir() / f"{name}.json").write_text(json.dumps({**previous, **current}, indent=1),
                                                            encoding="utf-8")
            if verbose and previous.get('mutants'):
                show_survivors(name, previous, reviewed)
                summaries.append(summary(name, previous))
                typer.echo(summaries[-1])
            continue
        rank += 1
        typer.echo(f"🧬 {f'[{rank}/{len(why)}] ' if len(why) > 1 else ''}{name}: mutation testing with profile "
                   f"'{profile}', {workers} worker(s)")
        result = measure(name, addons, graph, odoo_profile, chosen['skip'], workers, time_limit)
        if result is None or result.get('not_installed'):
            failed.append(name)
            continue
        now = datetime.now().isoformat(timespec='seconds')
        result = {'addon': name, 'date': now, 'profile': profile, 'odoo': odoo.major_version(odoo_profile),
                  'fingerprint': keys[name], **facts[name], **result}
        counts = report_html.mutation_counts(result)
        result['runs'] = previous.get('runs', []) + [{'date': now, **counts}]
        mark_new(result['mutants'], previous)
        results_dir().mkdir(parents=True, exist_ok=True)
        (results_dir() / f"{name}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
        if not result['mutants']:  # kept like any result: not made again while the addon does not change
            typer.echo(f"ℹ️ {name}: {NOTHING_TO_CHANGE}, no score")
            continue
        summaries.append(show_result(name, result, reviewed, verbose))
    if verbose and len(summaries) > 1:
        typer.echo("\n" + "\n".join(summaries))
    return failed


def show_result(name: str, result: dict, reviewed: dict, verbose: bool) -> str:
    """A measure just made, in the terminal; returns its summary."""
    if verbose:
        show_survivors(name, result, reviewed)
    line = f"{summary(name, result)} ({ui.duration(result['seconds'])})"
    typer.echo(line)
    for skipped in odoo.skipped_lines(result.get('skipped', {})):
        typer.echo(f"   {skipped}")
    if result.get('left_out'):
        typer.echo(f"   ⚠️ left out (failing or flaky without any change): {', '.join(result['left_out'])}")
    return line


def summary(name: str, result: dict) -> str:
    counts, value = report_html.mutation_counts(result), report_html.mutation_score(result)
    return (f"{'✅' if not counts['survived'] else '🔎'} {name}: {counts['killed']} change(s) noticed by the tests, "
            f"{counts['survived']} not noticed, {counts['not reached']} not reached by any test"
            + (f": score {value}%" if value is not None else ""))


def show_survivors(name: str, result: dict, reviewed: dict):
    """The changes no test notices, by file, worded like the report, with their id for reviewed.toml; those already
    reviewed are only counted."""
    survivors = [m for m in result['mutants'] if m.get('status') == 'survived']
    to_review = sorted((m for m in survivors if m['id'] not in reviewed), key=lambda m: (m['file'], m['line']))
    if to_review:
        typer.echo(f"\n🔎 {name}: no test fails if... (between brackets: the id for reviewed.toml)")
    file = None
    for mutant in to_review:
        if mutant['file'] != file:
            file = mutant['file']
            typer.echo(f"   {file}")
        words = report_html.change_words(mutant, lambda text: f"`{' '.join(text.split())}`")
        typer.echo(f"   {'new' if mutant.get('new') else '':<3} {mutant['line']:>5}  {mutant['function']}: {words}  "
                   f"[{mutant['id']}]")
    if len(survivors) > len(to_review):
        typer.echo(f"   {len(survivors) - len(to_review)} reviewed in reviewed.toml, not listed")
    if survivors:
        typer.echo("")


def register(app: typer.Typer):
    app.command()(mutation)
