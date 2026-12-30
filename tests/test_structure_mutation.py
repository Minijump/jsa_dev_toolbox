import ast
import importlib.metadata
import inspect
import json
import sys
import types

import pytest
import typer

from jsa.core import config
from jsa.core.addons import DependencyGraph
from jsa.structure import mutants, mutation, report, report_html, security
from jsa.structure.coverage import Result

MODEL = '''import logging
from odoo import fields, models, _
_logger = logging.getLogger(__name__)


class Sale(models.Model):
    _name = 'x.sale'
    amount = fields.Float(default=0.0)

    def compute(self, qty, price):
        """A docstring."""
        total = 0.0
        if qty > 10 and price:
            total = qty * price - 1
        elif not price:
            total += 2
        for line in self:
            if line.skip:
                continue
            line.amount = total
        self.write({'state': 'done'})
        _logger.info("done %s", total)
        if total < 0:
            raise ValueError(_("negative"))
        return total

    def action_open(self):
        self.message_post(body="opened")
        self.name = self.env['ir.sequence'].next_by_code('x.sale')
        if self.partner_id:
            self.message_post(body="partner")
        return {'type': 'ir.actions.act_window', 'res_model': 'x.sale', 'target': 'new'}

    def _private(self):
        return self.env['x'].create([(0, 0, {'a': 1})]), {}.get('k', 0.0), True
'''


def mutate(source, skip=()):
    found = []
    text = mutants.mutate_source(source, "models/sale.py", found, skip)
    return text, mutants.identify(found)


def test_the_mutants_of_a_model():
    text, found = mutate(MODEL)
    compile(text, "sale.py", "exec")
    changes = [(m["function"], m["op"], m["original"], m["mutated"]) for m in found]
    assert changes == [
        ("Sale.compute", "comparison", "qty > 10", "qty <= 10"),  # the opposite, never the boundary
        ("Sale.compute", "and/or", "qty > 10 and price", "qty > 10 or price"),
        ("Sale.compute", "arithmetic", "qty * price", "qty / price"),
        ("Sale.compute", "number", "1", "0"),
        ("Sale.compute", "arithmetic", "qty * price - 1", "qty * price + 1"),
        ("Sale.compute", "remove not", "not price", "price"),
        ("Sale.compute", "number", "2", "3"),
        ("Sale.compute", "arithmetic", "total += 2", "total -= 2"),
        ("Sale.compute", "negate condition", "line.skip", "not line.skip"),
        ("Sale.compute", "remove continue/break", "continue", ""),
        ("Sale.compute", "remove assignment", "line.amount = total", ""),
        ("Sale.compute", "remove call", "self.write({'state': 'done'})", ""),
        ("Sale.compute", "comparison", "total < 0", "total >= 0"),
        # the id of an x2many command, the default of .get(), are left alone
        ("Sale._private", "number", "0", "1"), ("Sale._private", "number", "1", "0"),
        ("Sale._private", "boolean", "True", "False")]
    # left alone: the first value of a local variable (total = 0.0), the number of a comparison, field definitions,
    # docstring, logging, raise and its message; action_open: chatter, a sequence name, the action returned, and the
    # `if` guarding a chatter message only
    assert "import jsa_mutant_switch as _jms" in text.splitlines()[0] or "import jsa_mutant_switch as _jms" in text
    assert [m["line"] for m in found[:2]] == [13, 13] and len({m["id"] for m in found}) == len(found)


def test_skip_leaves_out_the_methods_matching():
    assert mutate(MODEL, ["Sale.compute"])[1][0]["function"] == "Sale._private"
    assert {m["function"] for m in mutate(MODEL, ["_priv*"])[1]} == {"Sale.compute"}


def test_without_a_mutant_on_the_copy_behaves_like_the_original(monkeypatch):
    source = (
        "def price(qty, unit):\n"
        "    total = 0\n"
        "    if qty > 10:\n"
        "        total = qty * unit * 0.9\n"
        "    else:\n"
        "        total = qty * unit\n"
        "    return round(total, 2)\n")
    text, found = mutate(source)
    switch = types.SimpleNamespace(active=0)
    switch.m = lambda k: switch.active == k
    monkeypatch.setitem(sys.modules, "jsa_mutant_switch", switch)
    original, mutated = {}, {}
    exec(source, original)
    exec(text, mutated)
    # (a price with 3 decimals: without it, round(total, 2) -> round(total, 3) changes nothing, a test that misses it)
    cases = [(qty, unit) for qty in (0, 5, 10, 11, 20) for unit in (1, 2.5, 1.234)]
    assert [mutated["price"](*c) for c in cases] == [original["price"](*c) for c in cases]
    changed = []
    for mutant in found:  # each mutant on: the function does something else, for some input
        switch.active = mutant["index"]
        changed.append(any(mutated["price"](*c) != original["price"](*c) for c in cases))
    assert all(changed), [m for m, c in zip(found, changed) if not c]


class Records(list):  # a recordset, enough for the functions of RETURNS
    def filtered(self, keep):
        return Records(r for r in self if keep(r))

    def mapped(self, name):
        return [r[name] for r in self]


RETURNS = '''import re


def actives(lines):
    return lines.filtered(lambda l: l["active"])


def total(lines):
    return sum(lines.mapped("price"))


def count(lines):
    return len(lines)


def names(lines):
    return [l["name"] for l in lines if l["price"]]


def label(line):
    return line["name"] if line["active"] else "-"


def kept(lines):
    x = sum(lines.mapped("price"))  # a local variable: its kind is unknown when returned
    return x


def unsure(lines, start):
    found = re.search("a", "abc")
    return sum(lines, start), re.search("a", "abc"), found
'''


def test_a_returned_value_is_emptied_when_its_kind_is_sure_and_every_condition_negated(monkeypatch):
    text, found = mutate(RETURNS)
    changes = [(m["function"], m["op"], m["original"], m["mutated"]) for m in found]
    assert changes == [
        ("actives", "empty return", "lines.filtered(lambda l: l['active'])", "lines.filtered(lambda l: l['active'])[:0]"),
        ("total", "empty return", "sum(lines.mapped('price'))", "0"),
        ("count", "empty return", "len(lines)", "0"),
        ("names", "negate condition", "l['price']", "not l['price']"),  # the if of a comprehension
        ("names", "empty return", "[l['name'] for l in lines if l['price']]", "[]"),
        ("label", "negate condition", "line['active']", "not line['active']")]  # a if c else b
    # nothing for kept, unsure: a local variable, sum with a start (maybe not a number), re.search (a match)
    switch = types.SimpleNamespace(active=0)
    switch.m = lambda k: switch.active == k
    monkeypatch.setitem(sys.modules, "jsa_mutant_switch", switch)
    original, mutated = {}, {}
    exec(RETURNS, original)
    exec(text, mutated)
    lines = Records([{"name": "a", "price": 2, "active": True}, {"name": "b", "price": 0, "active": False}])
    calls = [(f, (lines,)) for f in ("actives", "total", "count", "names", "kept")] + [("label", (line,)) for line in lines]
    result = lambda functions: [functions[f](*arguments) for f, arguments in calls]
    assert result(mutated) == result(original)
    for mutant in found:  # each one does something else, and never crashes
        switch.active = mutant["index"]
        assert result(mutated) != result(original), mutant
    assert report_html._change_html(found[0]) == ("If <code>lines.filtered(lambda l: l[&#x27;active&#x27;])</code> is "
                                                  "returned empty, no test fails.")
    assert report_html._change_html(found[1]).endswith("is returned as 0, no test fails.")


def test_a_mutant_keeps_its_id_when_lines_move_and_a_new_one_when_its_code_changes():
    _, before = mutate(MODEL)
    _, moved = mutate("# a comment\n\n" + MODEL)
    assert [m["id"] for m in moved] == [m["id"] for m in before] and moved[0]["line"] == before[0]["line"] + 2
    _, changed = mutate(MODEL.replace("if total < 0:", "if total < 1:"))
    assert changed[-4]["id"] != before[-4]["id"] and changed[0]["id"] == before[0]["id"]
    twice = "def f(a, b):\n    return a > 1, a > 1\n"
    assert len({m["id"] for m in mutate(twice)[1]}) == 2  # the same change twice in a function: its rank tells them apart


def test_the_files_mutated_are_the_code_of_the_addon(tmp_path):
    addon = tmp_path / "my_addon"
    for rel in ("__init__.py", "__manifest__.py", "models/__init__.py", "models/sale.py", "tests/test_sale.py",
                "migrations/2.0/post.py", "hooks.py", "wizard/assign.py"):
        (addon / rel).parent.mkdir(parents=True, exist_ok=True)
        (addon / rel).write_text("x = 1\n")
    assert [rel for _, rel in mutants.code_files(addon)] == ["models/sale.py", "wizard/assign.py"]
    (addon / "models" / "sale.py").write_text(MODEL)
    out = tmp_path / "copies"
    mutants.main(str(addon), str(out), json.dumps(["Sale._private"]))
    found = json.loads((out / "mutants.json").read_text())
    assert len(found) == 13 and all(m["function"] == "Sale.compute" for m in found)
    assert "_jms.m(" in (out / "my_addon" / "models" / "sale.py").read_text()
    assert (out / "my_addon" / "tests" / "test_sale.py").read_text() == "x = 1\n"  # copied, not mutated


def test_settings_tags_and_names(capsys):
    assert mutation.settings({}) == {"addons": [], "skip": []}
    assert mutation.settings({"mutation": {"addons": ["a"], "skip": ["action_*"]}}) == {"addons": ["a"], "skip": ["action_*"]}
    for wrong, why in (({"mutation": {"addon": ["a"]}}, "has the key(s) addon, which do not exist"),
                       ({"mutation": {"skip": "x"}}, "skip must be a list of names")):
        with pytest.raises(typer.Exit):
            mutation.settings(wrong)
        assert why in capsys.readouterr().out
    assert mutation.test_tags("m", ["odoo.addons.m.tests.test_x.TestX.test_a", "odoo.addons.m.tests.test_y.TestY.test_b"]) \
        == "/m:TestX.test_a,/m:TestY.test_b"
    assert mutation.short_names(["odoo.addons.m.tests.test_x.TestX.test_a", "class:odoo.addons.m.tests.test_y.TestY"]) \
        == ["TestX.test_a", "TestY"]


RESULT = {
    "addon": "my_addon", "date": "2026-11-24T10:00:00", "odoo": 19, "seconds": 125, "tests": 4, "browser_tests": 1,
    "left_out": ["TestX.test_flaky"],
    "mutants": [
        {"id": "aaaaaaaaaa", "file": "models/sale.py", "line": 21, "function": "Sale.compute", "op": "remove call",
         "original": "self.write({'state': 'done'})", "mutated": "", "status": "survived", "killers": [], "new": True},
        {"id": "bbbbbbbbbb", "file": "models/sale.py", "line": 13, "function": "Sale.compute", "op": "comparison",
         "original": "qty > 10", "mutated": "qty <= 10", "status": "survived", "killers": [], "checked": True},
        {"id": "cccccccccc", "file": "models/sale.py", "line": 14, "function": "Sale.compute", "op": "arithmetic",
         "original": "qty * price", "mutated": "qty / price", "status": "killed", "killers": ["TestX.test_a"]},
        {"id": "dddddddddd", "file": "models/sale.py", "line": 35, "function": "Sale._private", "op": "boolean",
         "original": "True", "mutated": "False", "status": "not reached", "killers": []}],
    "runs": [{"date": "2026-11-20T10:00:00", "killed": 1, "survived": 3, "not reached": 1},
             {"date": "2026-11-24T10:00:00", "killed": 1, "survived": 2, "not reached": 1}]}


def test_the_report_lists_the_changes_no_test_notices(tmp_path):
    assert report_html.mutation_counts(RESULT) == {"killed": 1, "survived": 2, "not reached": 1}
    assert report_html.mutation_score(RESULT) == 33 and report_html.mutation_score({"mutants": []}) is None
    assert report_html.mutation_score_all(RESULT) == 25  # 1 noticed of the 4: the one not reached counts too
    (tmp_path / "mutation").mkdir()
    (tmp_path / "mutation" / "my_addon.json").write_text(json.dumps({**RESULT, "code": "f1"}))  # measured on code f1
    (tmp_path / "mutation" / "my_addon_odoo.log").write_text("not json")
    assert list(report.load_mutation(tmp_path)) == ["my_addon"]
    results = {"my_addon": Result(60, tests=4, statements=10, covered=6), "other": Result(50, tests=1, statements=2, covered=1)}
    report.write_reports({"my_addon": 40, "other": 5}, {"my_addon": ["base"], "other": []}, results, tmp_path,
                         {"my_addon": {"fingerprint": "f1"}, "other": {"fingerprint": "f9"}},
                         reviewed_changes={"bbbbbbbbbb": "the boundary has its own test elsewhere"})
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    # in the line of the addon (the user, 2026-12-25: no section of its own)
    assert 'id="mutation"' not in page
    start = page.index('<h3 id="addon-my_addon-mutation">')
    section = page[start:page.index("<h3>Dependencies</h3>", start)]
    assert ('Mutation testing <span class="hnote">33% of the changes reached · 25% of all · 1 not noticed '
            '(<span class="neg">+1 new</span>) · 1 reviewed · <button type="button" class="linky" '
            'data-dialog="how-mutation">how the scores are computed</button></span></h3>') in section
    assert section.index('<span class="tag">new</span><strong>Sale.compute</strong>') < section.index("Reviewed (1)")
    assert '1 new change no test notices: <a href="#addon-my_addon-mutation">my_addon</a> (1)' in page  # needs attention
    assert 'data-survivors="1"' in page and '<option value="survivors">Changes no test notices to review</option>' in page
    assert "If <code>self.write({&#x27;state&#x27;: &#x27;done&#x27;})</code> is removed, no test fails." in section
    assert "Reviewed: the boundary has its own test elsewhere" in section and "checked by a real install" in section
    assert "1 browser test (tours) not run" in section and "<code>TestX.test_flaky</code>" in section
    assert section.count('<button class="copy"') == 1 and 'aria-label="Scores of my_addon"' in section  # two runs: a chart
    assert '<polyline class="l1"' in section  # of the changes reached, of all: two lines
    entry = report_html.mutation_entry("my_addon", RESULT["mutants"][0])
    assert entry.startswith('[[mutation]]\nid = "aaaaaaaaaa"  # my_addon/models/sale.py:21 | Sale.compute | remove call\n')
    assert 'data-key="mutation"' in page and 'data-mutation="33"' in page and 'data-mutation="-1"' in page
    # the two scores with their formula, how the changes are made folded (not what mutation testing is): a pop-up
    how = page[page.index('<dialog id="how-mutation">'):page.index('</dialog>')]
    assert page.count('<dialog id="how-mutation">') == 1
    assert "<li><strong>of all the changes</strong> = noticed ÷ (noticed + not noticed + not reached)</li>" in how
    assert '<details class="how"><summary>How the changes are made</summary>' in how and "changes the code" not in how
    assert "<td>comparison</td>" in how and "<code>qty &gt; 10</code> → <code>qty &lt;= 10</code>" in how
    # Coverage, Mutation, Tests next to each other: as narrow as their content, Mutation not aligned right
    assert ('<th data-key="coverage" class="tight">Coverage</th><th data-key="mutation" class="tight">Mutation</th>'
            '<th data-key="tests" class="tight">Tests</th>') in page
    assert "out of date" not in page.lower()


def test_a_result_measured_on_other_code_is_kept_flagged_and_not_shown(tmp_path, capsys):
    (tmp_path / "mutation").mkdir()
    (tmp_path / "mutation" / "my_addon.json").write_text(json.dumps({**RESULT, "code": "f1"}))
    (tmp_path / "mutation" / "gone.json").write_text(json.dumps({**RESULT, "addon": "gone", "code": "f5"}))
    results = {"my_addon": Result(60, tests=4, statements=10, covered=6)}
    reviewed = {"bbbbbbbbbb": "the boundary has its own test elsewhere"}
    write = lambda code: report.write_reports({"my_addon": 40}, {"my_addon": ["base"]}, results, tmp_path,
                                              {"my_addon": {"fingerprint": code}}, reviewed_changes=reviewed)
    write("f2")  # its code changed (another branch): kept, flagged, not shown
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    start = page.index('<h3 id="addon-my_addon-mutation">')
    section = page[start:page.index("<h3>Dependencies</h3>", start)]
    assert 'Mutation testing <span class="hnote">out of date · <button' in section
    assert ("Its code changed since <code>jsa mutation</code> measured it: its result is kept, not shown, shown again "
            "once measured again (<code>jsa mutation my_addon</code>) or when the code is back (the branch it was "
            "measured on).") in section
    assert "of the changes reached" not in section and "they can go" not in page  # no score; its reviewed change is not stale
    assert '<span class="whole">out of date</span>' in page and 'data-mutation="-1"' in page  # the table: no score
    assert "no test notices:" not in page and '<dialog id="how-mutation">' in page  # attention; the pop-up
    assert 'id="addon-gone' not in page  # an addon no longer in the codebase: left out
    assert "🧬 Mutation testing out of date, not shown (their code changed): my_addon" in capsys.readouterr().out
    assert json.loads((tmp_path / "mutation" / "my_addon.json").read_text())["code"] == "f1"  # the data is kept
    write("f1")  # the code is back (the branch it was measured on): shown again
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert '<span class="whole">out of date</span>' not in page and '<span class="hnote">33% of the changes reached' in page
    current, outdated = report.current_mutation({"a": {"mutants": []}}, {"a": {"fingerprint": "x"}})
    assert current == {} and list(outdated) == ["a"]  # measured by jsa 0.46 or older: no code recorded, out of date


def test_the_report_names_every_rule_of_the_mutator():
    tree = ast.parse(inspect.getsource(mutants.Mutator))
    made = {call.args[1].value for call in ast.walk(tree) if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute) and call.func.attr in ("expr", "stmt") and len(call.args) > 1}
    assert made == {name for name, _, _ in mutants.RULES}


def test_reviewed_changes_in_their_own_section(tmp_path, capsys):
    path = tmp_path / "reviewed.toml"
    path.write_text('[[security]]\nid = "s"\nreason = "fine"\n\n[[mutation]]\nid = "m"\nreason = "cannot matter"\n',
                    encoding="utf-8")
    assert security.load_reviewed(path) == {"s": "fine"}
    assert security.load_reviewed(path, "mutation") == {"m": "cannot matter"}
    path.write_text('[[mutation]]\nid = "m"\n', encoding="utf-8")
    with pytest.raises(typer.Exit):
        security.load_reviewed(path, "mutation")
    assert "[[mutation]] #1 (m): say in reason why it is fine" in capsys.readouterr().out


def test_the_reviewed_lines_matching_no_missed_change_anymore_can_go():
    state = {"my_addon": {"loc": 10, "depends": [], "coverage": 60, "tests": 4, "failed": []}}
    page = lambda reviewed, results: report_html.render(
        state, report.summarize(state), None, None, None, [], [], {},
        {"generated_at": "2026-11-24T10:00:00", "mutation": results, "reviewed_changes": reviewed})
    reviewed = {"bbbbbbbbbb": "still missed", "cccccccccc": "a test notices it now", "zzzzzzzzzz": "its code changed"}
    told = page(reviewed, {"my_addon": RESULT})
    attention = told[told.index('<section id="attention">'):told.index("</section>")]  # at the end of Needs attention
    assert ('2 <code>[[mutation]]</code> lines of <code>reviewed.toml</code> match no change the tests miss anymore '
            '(the code changed or was removed, or a test notices it now), they can go: <code>cccccccccc</code>, '
            '<code>zzzzzzzzzz</code>') in attention
    assert "they can go" not in page({"bbbbbbbbbb": "still missed"}, {"my_addon": RESULT})
    assert "they can go" not in page(reviewed, {})  # jsa mutation never run: nothing said


def test_mutation_needs_linux_and_addons(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mutation.sys, "platform", "win32")
    with pytest.raises(typer.Exit):
        mutation.mutation(["a"], "19", 0, False, only=None, changed=False)
    assert "runs on Linux only" in capsys.readouterr().out
    monkeypatch.setattr(mutation.sys, "platform", "linux")
    monkeypatch.setattr(config, "load_config", lambda required=True: {})
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path])
    with pytest.raises(typer.Exit):
        mutation.mutation(None, "19", 0, False, only=None, changed=False)
    assert "❌ No installable addon in the folders of [codebase] addons_roots" in capsys.readouterr().out


def test_mutation_without_a_profile_takes_the_one_of_the_addons_version(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "__manifest__.py").write_text("{'name': 'a', 'version': '19.0.1.0.0'}")
    monkeypatch.setattr(mutation.sys, "platform", "linux")
    monkeypatch.setattr(config, "load_config", lambda required=True: {"profiles": {"17": {}, "19": {}}})
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path])
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: int(profile["name"]))
    chosen = []
    monkeypatch.setattr(config, "load_profile", lambda name, conf: chosen.append(name) or {"name": name})
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: (_ for _ in ()).throw(typer.Exit(code=3)))  # stop
    for profile in (None, "17"):
        chosen.clear()
        with pytest.raises(typer.Exit):
            mutation.mutation(["a"], profile, 0, False, None, only=None, changed=False)
        assert chosen[-1] == (profile or "19")  # -p always wins; without it, the profile of the addons' version


def test_a_change_no_test_notices_anymore_is_new():
    previous = {"mutants": [{"id": "a", "status": "survived"}, {"id": "b", "status": "killed"}]}
    mutants = [{"id": "a", "status": "survived"}, {"id": "b", "status": "survived"}, {"id": "c", "status": "killed"}]
    mutation.mark_new(mutants, previous)
    assert [m.get("new") for m in mutants] == [None, True, None]  # b: noticed before, not anymore
    first = [{"id": "a", "status": "survived"}]
    mutation.mark_new(first, {})
    assert "new" not in first[0]  # a first measure: nothing to compare with


def test_the_addons_named_listed_in_the_config_or_every_one(tmp_path, monkeypatch, capsys):
    for name, installable in (("a", True), ("b", True), ("off", False)):
        (tmp_path / "roots" / name).mkdir(parents=True)
        (tmp_path / "roots" / name / "__manifest__.py").write_text(f"{{'name': '{name}', 'installable': {installable}}}")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path / "roots"])
    conf = {"mutation": {"addons": ["a"]}}
    assert mutation.addons_of(conf, ["b", "b"]) == ["b"] and capsys.readouterr().out == ""
    assert mutation.addons_of(conf) == ["a"]
    assert "those of [mutation] addons in config.toml" in capsys.readouterr().out
    assert mutation.addons_of({}) == ["a", "b"]  # not the one that is not installable
    assert "no [mutation] addons in config.toml: every addon" in capsys.readouterr().out


def test_why_an_addon_is_run_again_by_jsa_mutation():
    facts = {"code": "x", "odoo_commit": "c1", "rules": 2, "skip": []}
    result = {"fingerprint": "k", **facts}
    assert mutation.out_of_date(result, "k", facts) == []
    codebase = mutation.codebase
    for last, why in (({}, codebase.NEVER), ({**result, "code": "y"}, report.CHANGED),
                      ({**result, "odoo_commit": "c0", "code": "y"}, codebase.ODOO_CHANGED),
                      ({**result, "rules": 1}, codebase.RULES_CHANGED),
                      ({**result, "skip": ["f"]}, "[mutation] skip of config.toml changed since"),
                      ({"fingerprint": "k", "code": "x"}, "measured by an older jsa, and something changed since "
                       "(their code, Odoo, or jsa itself)")):  # 0.55 or older: only the code was recorded
        assert mutation.out_of_date(last, "other", facts)[0] == why
    now, last = {**facts, "own": "o", "needs": "n"}, {**result, "code": "y", "own": "o", "needs": "n"}
    assert mutation.out_of_date(last, "other", now) == []  # only the tests of a dependency changed
    assert mutation.out_of_date({**last, "needs": "m"}, "other", now) == [report.DEPENDENCY]


def test_structure_runs_jsa_mutation_first_then_makes_one_report(tmp_path, monkeypatch, capsys):
    codebase = mutation.codebase
    calls = []
    monkeypatch.setattr(mutation.sys, "platform", "linux")
    monkeypatch.setattr(config, "load_config", lambda: {"profiles": {"19": {}}})
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path])
    monkeypatch.setattr(mutation, "addons_of", lambda conf, names=None: calls.append("addons") or ["a"])
    monkeypatch.setattr(codebase, "profile_of_addons", lambda conf, roots: calls.append("profile") or "19")
    monkeypatch.setattr(codebase, "coverage_profile_of", lambda name, conf: {"name": name})
    monkeypatch.setattr(codebase, "analyse", lambda *args, **kwargs: calls.append(("report", args[3], bool(args[4]))))
    failed = []
    monkeypatch.setattr(mutation, "measure_addons", lambda conf, names, profile, workers=0, force=False, changed_only=False:
                        calls.append(("mutation", names, profile, force)) or failed)
    run = lambda mutating, coverage=True, force=False: codebase.structure(
        coverage_enabled=coverage, profile=None, standard_tests=False, with_mutation=mutating, force=force, changed=False,
        database_name=None, with_code=False, open_it=False)
    run(True, force=True)  # the addons checked first, the profile chosen once, mutation testing, then one report
    assert calls == ["addons", "profile", ("mutation", ["a"], "19", True), ("report", "19", True)]
    calls.clear()
    run(False, coverage=False)  # by default: no mutation testing, no profile needed
    assert calls == [("report", None, False)]
    calls.clear()
    failed.append("a")  # an addon that could not be measured: the report is still made, then exit 1
    with pytest.raises(typer.Exit):
        run(True, coverage=False)
    assert calls[-1] == ("report", "19", False) and "❌ jsa mutation could not measure: a" in capsys.readouterr().out



def test_an_addon_with_nothing_to_change_is_measured_and_kept(tmp_path, monkeypatch, capsys):
    # the user's crash (2026-12-24): 0 mutants, the summary line read the duration measure() did not return
    (tmp_path / "roots" / "plain").mkdir(parents=True)
    (tmp_path / "roots" / "plain" / "__manifest__.py").write_text("{'name': 'plain', 'depends': ['base']}")
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path / "out")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path / "roots"])
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {"python": "python", "db_prefix": "t",
                                                                    "odoo_root": "odoo", "enterprise": None})
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: "odoo")
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: 19)

    class Made:  # the mutants script found nothing to change
        returncode = 0

        def communicate(self):
            return "", ""

    def made(profile, script, addon, copies, skip, **kw):
        (tmp_path / copies / "mutants.json").write_text("[]")
        return Made()

    monkeypatch.setattr(mutation, "python_script", made)
    for _ in range(2):
        assert mutation.measure_addons({}, ["plain"], "19") == []
    out = capsys.readouterr().out
    assert "ℹ️ plain: nothing to change in its code (jsa only changes the code inside functions), no score" in out
    assert "🧬 Mutation testing, plain: 1 to measure\n   never measured: plain\n" in out
    assert "♻️ Mutation testing, plain: up to date, nothing to measure" in out  # kept: not made again
    result = json.loads((tmp_path / "out" / "mutation" / "plain.json").read_text())
    section = report_html._addon_mutation("plain", result, {})
    assert "Nothing to change in its code: jsa only changes the code inside functions." in section
    assert '<span class="hnote">nothing to change · <button' in section and "Every change the tests reach" not in section


def test_verbose_lists_the_changes_no_test_notices_then_the_summary(tmp_path, monkeypatch, capsys):
    for name in ("acme", "other"):
        (tmp_path / "roots" / name).mkdir(parents=True)
        (tmp_path / "roots" / name / "__manifest__.py").write_text("{'depends': ['base']}")
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path / "out")
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path / "roots"])
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {})
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: "odoo")
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: 19)
    (tmp_path / "reviewed.toml").write_text('[[mutation]]\nid = "ccc"\nreason = "same result"\n')
    change = lambda id_, line, op, original, mutated, status="survived": {
        "id": id_, "file": "models/sale.py", "line": line, "function": "Sale.f", "op": op, "original": original,
        "mutated": mutated, "status": status}
    found = [change("bbb", 9, "remove call", "self.post(\n    1)", ""), change("aaa", 4, "comparison", "a > b", "a <= b"),
             change("ccc", 5, "number", "1", "2"), change("ddd", 6, "number", "3", "4", "killed"),
             change("eee", 7, "number", "5", "6", "not reached")]
    monkeypatch.setattr(mutation, "measure", lambda *a: {"mutants": [dict(m) for m in found], "tests": 3, "seconds": 65})

    mutation.measure_addons({}, ["acme"], "19")
    quiet = capsys.readouterr().out
    assert "a <= b" not in quiet and "1 change(s) noticed by the tests, 3 not noticed, 1 not reached" in quiet
    # unchanged: its last result listed, nothing measured; a summary only once
    mutation.measure_addons({}, ["acme"], "19", verbose=True)
    out = capsys.readouterr().out
    assert "♻️ Mutation testing, acme: up to date" in out and out.count("score 25%") == 1
    lines = out.splitlines()
    first = next(i for i, line in enumerate(lines) if "no test fails if" in line)
    assert lines[first + 1:first + 7] == [
        "   models/sale.py",
        "           4  Sale.f: `a > b` becomes `a <= b`  [aaa]",
        "           9  Sale.f: `self.post( 1)` is removed  [bbb]",
        "   1 reviewed in reviewed.toml, not listed", "",
        "🔎 acme: 1 change(s) noticed by the tests, 3 not noticed, 1 not reached by any test: score 25%"]
    # several addons: the summaries together at the end
    mutation.measure_addons({}, ["acme", "other"], "19", verbose=True)
    lines = capsys.readouterr().out.rstrip().splitlines()
    assert lines[:2] == ["🧬 Mutation testing, 2 addons: 1 up to date, 1 to measure", "   never measured: other"]
    end = lines[-2:]
    assert end[0].startswith("🔎 acme: ") and end[1].startswith("🔎 other: ") and end[1].endswith("(1m05s)")


def test_only_picks_a_file_a_class_a_function_or_an_id():
    mutant = lambda id_, file, function: {"id": id_, "file": file, "function": function}
    found = [mutant("a1", "models/sale.py", "Sale.total"), mutant("a2", "models/sale.py", "SaleLine.total"),
             mutant("a3", "wizard/sale.py", "Send.run.inner"), mutant("a4", "models/resale.py", "Resale._total")]
    ids = lambda *only: [m["id"] for m in mutation.picked(found, "acme", list(only))]
    assert ids("Sale") == ["a1"] and ids("Sale.total") == ["a1"] and ids("total") == ["a1", "a2"]
    assert ids("Send.run") == ["a3"] and ids("a4") == ["a4"] and ids("a4", "Send") == ["a3", "a4"]
    assert ids("models/sale.py") == ["a1", "a2"] and ids("sale.py") == ["a1", "a2", "a3"]
    assert ids("../addons/acme/models/sale.py") == ["a1", "a2"] and ids("../addons/other/models/sale.py") == []
    assert ids("") == ids("sal") == ids("Sale.tot") == ids("models") == []


def test_only_leaves_tests_aside_when_nothing_but_their_files_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: profile["odoo"])
    shop, base = tmp_path / "shop", tmp_path / "shop_base"
    for path, text in {shop / "models" / "sale.py": "x = 1", base / "a.py": "y = 1",
                       shop / "tests" / "__init__.py": "from . import test_a, test_b, test_c\n",
                       shop / "tests" / "common.py": "class Common: pass",
                       shop / "tests" / "test_a.py": "from .common import Common", shop / "tests" / "test_b.py": "b = 1",
                       shop / "tests" / "test_c.py": "from .test_a import TestA"}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    addons = {"shop": shop, "shop_base": base}
    graph = DependencyGraph({"shop": ["shop_base", "sale"], "shop_base": [], "sale": []}, custom=addons)
    measured = lambda odoo="1", skip=(): mutation.measured_on("shop", addons, graph, {"odoo": odoo}, list(skip))
    found = [{"index": 3, "file": "models/sale.py", "function": "Sale.f"}, {"index": 4, "file": "models/sale.py", "function": "Sale.f"},
             {"index": 7, "file": "models/sale.py", "function": "Sale.g"}]
    test = lambda name: f"odoo.addons.shop.tests.{name}"
    ran = {"web": [], "reached": {test("test_a.TestA.test_f"): [3, 4], test("test_a.TestA.test_g"): [7],
                                  test("test_b.TestB.test_none"): [], test("test_b.TestB.test_both"): [4, 7]}}
    last = {"mutants": [], "reach": json.loads(json.dumps(mutation.reach(found, ran, measured())))}
    aside = lambda function="Sale.f", now=None: mutation.not_concerned("shop", shop, last, now or measured(), {f"models/sale.py {function}"})
    assert aside() == ([test("test_a.TestA.test_g"), test("test_b.TestB.test_none")], "")
    assert aside("Sale.g") == ([test("test_a.TestA.test_f"), test("test_b.TestB.test_none")], "")
    # a test file changed, a new one: all of their tests run
    (shop / "tests" / "test_b.py").write_text("b = 2")
    (shop / "tests" / "test_new.py").write_text("n = 1")
    (shop / "tests" / "__init__.py").write_text("from . import test_a, test_b, test_c\nfrom . import test_new\n")
    assert aside() == ([test("test_a.TestA.test_g")], "")
    # what the other tests may use: every test runs
    before = {path: path.read_text() for path in shop.rglob("*.py")} | {base / "a.py": "y = 1"}
    for path, text, why in ((shop / "tests" / "common.py", "class Common: x = 1", "share"),
                            (shop / "tests" / "test_a.py", "a = 2", "share"),  # test_c uses its class
                            (shop / "tests" / "__init__.py", "from . import test_a\ndef helper(): pass", "share"),
                            (shop / "models" / "sale.py", "x = 2", "its code"), (base / "a.py", "y = 2", "its code")):
        path.write_text(text)
        assert aside()[0] == [] and why in aside()[1], path
        path.write_text(before[path])
    (shop / "tests" / "data.xml").write_text("<odoo/>")
    assert aside()[0] == [] and "share" in aside()[1]
    (shop / "tests" / "data.xml").unlink()
    assert aside()[0] and aside(now=measured(odoo="2"))[0] == aside(now=measured(skip=["Sale.h"]))[0] == []
    # no complete run, or by an older jsa
    assert mutation.not_concerned("shop", shop, {}, measured(), set()) == ([], "no complete 'jsa mutation' of it yet")
    assert "--force" in mutation.not_concerned("shop", shop, {"mutants": []}, measured(), set())[1]


def test_only_is_shown_and_not_saved(tmp_path, monkeypatch, capsys):
    (tmp_path / "roots" / "acme").mkdir(parents=True)
    (tmp_path / "roots" / "acme" / "__manifest__.py").write_text("{'depends': ['base']}")
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path / "out")
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path / "roots"])
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {})
    monkeypatch.setattr(mutation, "require_linux", lambda: None)
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: "odoo")
    monkeypatch.setattr(mutation.codebase, "analyse", lambda *a, **k: pytest.fail("the report is not made"))
    (tmp_path / "out" / "mutation").mkdir(parents=True)
    saved = tmp_path / "out" / "mutation" / "acme.json"
    saved.write_text('{"mutants": [], "reach": {}}')
    calls = []

    def measure(name, *args, only, previous):
        calls.append((name, only, previous))
        return {"mutants": [{"id": "aaa", "file": "models/sale.py", "line": 4, "function": "Sale.f", "op": "comparison",
                             "original": "a > b", "mutated": "a <= b", "status": "survived"}], "tests": 3, "seconds": 12}

    monkeypatch.setattr(mutation, "measure", measure)
    run = lambda names, force=False: mutation.mutation(names, profile="19", workers=0, force=force, verbose=False, only=["Sale.f"], changed=False)
    run(["acme"])
    out = capsys.readouterr().out
    assert "4  Sale.f: `a > b` becomes `a <= b`  [aaa]" in out and "Report updated" not in out
    assert "🔎 acme, Sale.f: 0 change(s) noticed by the tests, 1 not noticed" in out
    assert saved.read_text() == '{"mutants": [], "reach": {}}' and len(list(saved.parent.iterdir())) == 1
    run(["acme"], force=True)  # what the last complete run says is ignored
    assert calls == [("acme", ["Sale.f"], {"mutants": [], "reach": {}}), ("acme", ["Sale.f"], {})]
    for names in (None, ["acme", "other"], ["unknown"]):
        with pytest.raises(typer.Exit):
            run(names)
    assert len(calls) == 2


def test_the_result_of_an_addon_above_the_one_changed_is_kept_and_marked(tmp_path, monkeypatch, capsys):
    roots, out, measured = tmp_path / "roots", tmp_path / "out", []
    for name, dep in (("low", "base"), ("top", "low")):
        (roots / name / "tests").mkdir(parents=True)
        (roots / name / "__manifest__.py").write_text(f"{{'name': '{name}', 'depends': ['{dep}']}}")
    monkeypatch.setattr(config, "ANALYSIS_DIR", out)
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [roots])
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {"python": "python"})
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: "odoo")
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: 19)
    monkeypatch.setattr(mutation, "measure", lambda name, *args: measured.append(name) or {
        "mutants": [{"id": "x", "status": "killed"}], "tests": 3, "seconds": 1})

    def run(**options):
        measured.clear()
        mutation.measure_addons({}, ["low", "top"], "19", **options)
        return list(measured)

    def page():
        mutation.codebase.analyse({}, [roots], out, overview=False)
        return (out / "report.html").read_text(encoding="utf-8")

    assert run() == ["low", "top"]
    for name in ("low", "top"):  # by jsa 0.59 or older: the report records what is missing while nothing changed
        result = mutation.load(name)
        (out / "mutation" / f"{name}.json").write_text(json.dumps({k: v for k, v in result.items() if k not in ("own", "needs")}))
    page()
    assert mutation.load("top")["own"] == result["own"]
    # by jsa 0.46 or older, no code at all: out of date until jsa mutation, which records it without measuring
    (out / "mutation" / "top.json").write_text(json.dumps({k: v for k, v in result.items() if k not in ("code", "own", "needs")}))
    assert '<span class="whole">out of date</span>' in page() and run() == []
    assert '<span class="whole">out of date</span>' not in page() and mutation.load("top") == result
    (roots / "low" / "tests" / "test_a.py").write_text("a = 1")  # only a test of low
    assert "marked ≈" not in page() and run() == ["low"] and run() == []
    (roots / "low" / "a.py").write_text("a = 1")  # its code
    text = page()
    assert text.count(report_html.OLDER + "100%") == 1 and '<span class="whole">out of date</span>' in text  # top; low
    assert "≈ Measured before a change in an addon it depends on: may no longer be exact." in text
    capsys.readouterr()
    assert run(changed_only=True) == ["low"] and run(changed_only=True) == []
    assert "1 left as they are (--changed), 1 to measure\n   changed: low" in capsys.readouterr().out
    assert page().count(report_html.OLDER + "100%") == 1  # still marked: --changed did not say it was up to date
    assert run() == ["top"] and "marked ≈" not in page()


def test_an_addon_whose_web_tests_an_older_jsa_did_not_run_is_measured_again(tmp_path, monkeypatch, capsys):
    (tmp_path / "roots" / "shop").mkdir(parents=True)
    (tmp_path / "roots" / "shop" / "__manifest__.py").write_text("{'name': 'shop', 'depends': ['base']}")
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path / "out")
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path / "roots"])
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {"python": "python", "db_prefix": "t",
                                                                    "odoo_root": "odoo", "enterprise": None})
    monkeypatch.setattr(mutation, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(mutation.odoo, "source_version", lambda profile: "odoo")
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: 19)
    measured = []
    results = [{"browser_tests": 2}, {"skipped": {"TestTour.test_a": "Chrome executable not found"}}]
    monkeypatch.setattr(mutation, "measure", lambda name, *args: measured.append(name) or {
        "mutants": [{"id": "x", "status": "killed"}], "tests": 3, "seconds": 1, **results[len(measured) - 1]})
    for _ in range(3):
        mutation.measure_addons({}, ["shop"], "19")
    assert len(measured) == 2  # the result of the older jsa (browser_tests) is replaced, the new one is kept
    assert "⚠️ 1 test skipped (Chrome executable not found, see jsa doctor): TestTour.test_a" in capsys.readouterr().out
    section = report_html._addon_mutation("shop", mutation.load("shop"), {})
    assert ("1 test skipped (Chrome executable not found), what only they check counts as not noticed: "
            "<code>TestTour.test_a</code>") in section


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the driver copies its process (fork)")
def test_a_stuck_copy_is_stopped_with_the_browser_it_started(monkeypatch):
    import subprocess
    import time
    monkeypatch.setitem(sys.modules, "jsa_mutant_switch", types.SimpleNamespace(REC=None, ACTIVE=0))
    from jsa.structure import mutation_driver as driver
    database = types.SimpleNamespace(close_all=lambda: None)
    browsers = lambda: subprocess.run(["pgrep", "-f", "sleep 61.7"], capture_output=True, text=True).stdout.split()

    def test(ends):
        subprocess.Popen(["sleep", "61.7"])
        if not ends:
            time.sleep(60)
        return browsers()

    assert driver.in_child(lambda: test(False), 1, database) == ("timeout", None)
    status, running = driver.in_child(lambda: test(True), 10, database)
    assert status == "ok" and len(running) == 1  # the one of the copy that ended; the first one was already stopped
    time.sleep(0.2)
    assert browsers() == []
    assert driver.in_child(lambda: 1 / 0, 10, database)[0] == "crash"


@pytest.mark.skipif(tuple(int(n) for n in importlib.metadata.version("typer").split(".")[:2]) < (0, 16),
                    reason="needs the typer version asked by pyproject.toml")
def test_the_options_of_before_are_refused(monkeypatch):
    # --all, --addons and the values of --mutation (0.47 to 0.55): an error, nothing runs
    from typer.testing import CliRunner
    app = typer.Typer()
    for feature in (mutation, mutation.codebase):
        feature.register(app)
    monkeypatch.setattr(config, "load_config", lambda: pytest.fail("it ran"))
    for args in (["mutation", "a", "--all"], ["mutation", "--addons", "all"], ["structure", "-c", "--all"],
                 ["structure", "--mutation", "measured"]):
        assert CliRunner().invoke(app, args).exit_code == 2, args
    shown = CliRunner().invoke(app, ["structure", "--help"], env={"COLUMNS": "200"}).output
    assert "--force" in shown and "[mutation] addons of config.toml" in shown and "--all" not in shown


def test_an_addon_that_does_not_install_has_no_result(tmp_path, monkeypatch):
    # jsa backfill counts it as nothing noticed; jsa mutation says it failed and keeps its previous result
    monkeypatch.setattr(config, "ANALYSIS_DIR", tmp_path)
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {})
    monkeypatch.setattr(mutation, "Addons", lambda *args, **kw: types.SimpleNamespace(
        paths={"sale": tmp_path}, graph=mutation.DependencyGraph({"sale": []}, custom=["sale"]), own={"sale": "x"}, version="v",
        key=lambda name: "k"))
    monkeypatch.setattr(mutation.odoo, "major_version", lambda profile: 19)
    monkeypatch.setattr(mutation, "measure", lambda *args: {"not_installed": True, "mutants": [{"status": "not reached"}]})
    assert mutation.measure_addons({}, ["sale"], "19") == ["sale"]
    assert not (tmp_path / "mutation" / "sale.json").exists()
