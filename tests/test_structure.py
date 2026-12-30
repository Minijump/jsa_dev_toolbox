import json
import os
import subprocess
from datetime import datetime, timezone

import pytest
import typer

from jsa.core import addons, config, odoo
from jsa.structure import codebase, report, report_html
from jsa.structure.coverage import NO_REPORT, NOT_INSTALLABLE, Result


def make_addon(root, name, manifest="{'depends': ['base']}"):
    addon = root / name
    (addon / "models").mkdir(parents=True)
    (addon / "__manifest__.py").write_text(manifest)
    return addon


def test_manifest_and_loc(tmp_path):
    addon = make_addon(tmp_path, "my_addon", "# comment\n{'name': 'x', 'depends': ['sale'], 'installable': False}")
    (addon / "models" / "a.py").write_text("a = 1\nb = 2\n")  # 3 lines (counts the trailing one)
    (addon / "views.xml").write_text("<odoo/>")
    (addon / "tests").mkdir()
    (addon / "tests" / "test_a.py").write_text("ignored\n" * 50)
    (addon / "README.md").write_text("ignored\n" * 50)
    manifest = addons.read_manifest(addon)
    assert manifest["depends"] == ["sale"] and manifest["installable"] is False
    # a.py: 3, views.xml: 1, __manifest__.py: 2 (tests/ and non-code files are ignored)
    assert codebase.count_loc(addon) == 6


def test_find_addons(tmp_path):
    make_addon(tmp_path, "b")
    make_addon(tmp_path, "a")
    (tmp_path / "not_an_addon").mkdir()
    assert [a.name for a in addons.find_addons([tmp_path, tmp_path / "missing"])] == ["a", "b"]


def test_a_manifest_that_cannot_be_read_is_left_out(tmp_path, capsys):
    make_addon(tmp_path, "good")
    make_addon(tmp_path, "typo", "{'depends': ['base'],,}")
    assert addons.read_manifests(addons.find_addons([tmp_path])) == {"good": {"depends": ["base"]}}
    assert "typo: its __manifest__.py cannot be read" in capsys.readouterr().out
    addons.read_manifests(addons.find_addons([tmp_path]), warn=False)
    assert capsys.readouterr().out == ""


def test_fingerprints_follow_custom_dependencies(tmp_path):
    a, b, c = make_addon(tmp_path, "a"), make_addon(tmp_path, "b"), make_addon(tmp_path, "c")
    graph = addons.DependencyGraph({"a": ["base"], "b": ["a"], "c": ["base"]}, custom={"a", "b", "c"})
    paths = {"a": a, "b": b, "c": c}
    before = codebase.fingerprints(paths, graph)
    (a / "models" / "x.py").write_text("changed = True")
    after = codebase.fingerprints(paths, graph)
    assert before["a"] != after["a"] and before["b"] != after["b"]  # b depends on a
    assert before["c"] == after["c"]


def test_why_an_addon_is_measured_again_is_said(capsys):
    key = {"fingerprint": "x", "schema": 2, "profile": "19", "standard_version": "c1", "coverage_rules": 7}
    last = {"coverage": 80, **key, "odoo": 19}
    assert codebase.out_of_date(last, key) == []
    assert codebase.out_of_date(last, {"fingerprint": "x", "schema": 2}) == []  # without -c: only the code counts
    for changed, why in (({"coverage": None}, codebase.NEVER), ({"fingerprint": "y"}, report.CHANGED),
                         ({"standard_version": "c0"}, codebase.ODOO_CHANGED), ({"coverage_rules": 6}, codebase.RULES_CHANGED),
                         ({"standard_version": "c0", "fingerprint": "y"}, codebase.ODOO_CHANGED),  # what concerns them all
                         ({"profile": "17"}, "last measured with another profile")):
        assert codebase.out_of_date({**last, **changed}, key)[0] == why
    codebase.say_what_runs("📊", "Coverage", ["a", "b", "c", "d"], {"d": codebase.NEVER, "a": report.CHANGED, "b": report.CHANGED})
    codebase.say_what_runs("📊", "Coverage", ["a", "b"], dict.fromkeys("ab", codebase.ODOO_CHANGED))
    codebase.say_what_runs("📊", "Coverage", ["a"], {})
    assert capsys.readouterr().out.splitlines() == [
        "📊 Coverage, 4 addons: 1 up to date, 3 to measure",
        "   never measured: d",
        "   changed (or an addon they depend on): a, b",
        "📊 Coverage, 2 addons: 2 to measure",
        "   Odoo (or enterprise) changed since their last measure: all of them",
        "♻️ Coverage, a: up to date, nothing to measure (--force measures again)"]


def test_the_tests_of_a_dependency_do_not_count_unless_they_are_used(tmp_path):
    low, mid, top = (make_addon(tmp_path, name, f"{{'depends': ['{dep}']}}")
                     for name, dep in (("low", "base"), ("mid", "low"), ("top", "mid")))
    (low / "tests").mkdir()
    (low / "tests" / "common.py").write_text("class Common: pass\n")
    graph = addons.DependencyGraph({"low": ["base"], "mid": ["low"], "top": ["mid"]}, custom={"low", "mid", "top"})
    code = lambda: codebase.code_of({"low": low, "mid": mid, "top": top}, graph)
    n = iter(range(100))

    def why(change):  # what the change of a file does to the last measure of each addon
        before = code()
        change.parent.mkdir(exist_ok=True)
        change.write_text(change.read_text() + f"\n# {next(n)}\n" if change.exists() else "x = 1\n")
        return [report.code_changed(before[name], after) for name, after in code().items()]

    # a test added in low: only low is to measure again
    assert why(low / "tests" / "test_low.py") == [report.OWN, None, None]
    # its code: those above are the same, but may give another result
    assert why(low / "models" / "x.py") == [report.OWN, report.DEPENDENCY, report.DEPENDENCY]
    assert why(low / "static" / "x.js") == [report.OWN, report.DEPENDENCY, report.DEPENDENCY]
    assert why(top / "models" / "x.py") == [None, None, report.OWN]
    # mid uses the tests of low: they count for it, and for what depends on it
    (mid / "tests").mkdir()
    (mid / "tests" / "common.py").write_text("from odoo.addons.low.tests.common import Common\n")
    assert why(low / "tests" / "common.py") == [report.OWN, report.DEPENDENCY, report.DEPENDENCY]
    (mid / "tests" / "common.py").write_text("# the tests of another addon\n")
    assert why(low / "tests" / "common.py") == [report.OWN, None, None]
    # low loads a file of its tests itself; the ones of its web tests (static/tests) are not that folder
    (low / "__manifest__.py").write_text("{'depends': ['base'], 'assets': {'web.assets_tests': ['low/static/tests/**/*']}}")
    assert why(low / "tests" / "common.py") == [report.OWN, None, None]
    (low / "__manifest__.py").write_text("{'depends': ['base'], 'demo': ['tests/demo.xml']}")
    assert why(low / "tests" / "common.py") == [report.OWN, report.DEPENDENCY, report.DEPENDENCY]
    # a measure of jsa 0.59 or older: nothing says which code changed
    now = code()["top"]
    assert report.code_changed({"fingerprint": now["fingerprint"]}, now) is None
    assert report.code_changed({"fingerprint": "before"}, now) == report.CHANGED


def test_changed_leaves_the_addons_that_did_not_change_themselves(capsys):
    reasons = {"low": [codebase.ODOO_CHANGED, report.OWN], "top": [report.DEPENDENCY], "same": [],
               "odoo": [codebase.ODOO_CHANGED], "new": [codebase.NEVER], "rules": [codebase.RULES_CHANGED, report.DEPENDENCY]}
    assert codebase.to_run(reasons)[0] == {"low": codebase.ODOO_CHANGED, "top": report.DEPENDENCY, "odoo": codebase.ODOO_CHANGED,
                                           "new": codebase.NEVER, "rules": codebase.RULES_CHANGED}
    assert codebase.to_run(reasons, forced="again")[0]["same"] == "again"
    why, left = codebase.to_run(reasons, changed_only=True)
    assert why == {"low": report.OWN, "new": codebase.NEVER, "rules": codebase.RULES_CHANGED} and left == ["top", "odoo"]
    codebase.say_what_runs("📊", "Coverage", list(reasons), why, left)
    codebase.say_what_runs("📊", "Coverage", ["top", "same"], {}, ["top"])
    assert capsys.readouterr().out.splitlines() == [
        "📊 Coverage, 6 addons: 1 up to date, 2 left as they are (--changed), 3 to measure", "   changed: low",
        "   never measured: new", "   jsa measures differently since its last update: rules",
        "♻️ Coverage, 2 addons: none changed itself, nothing to measure (1 out of date, measured without --changed)"]


OLD = {"a": {"loc": 10, "coverage": 50, "depends": ["base"], "tests": 4, "failed": ["T.old"], "statements": 100, "covered": 50},
       "b": {"loc": 5, "coverage": 80, "depends": [], "tests": 2, "failed": [], "statements": 10, "covered": 8},
       "gone": {"loc": 1, "coverage": None, "depends": []}}
NEW = {"a": {"loc": 15, "coverage": 60, "depends": ["base", "sale"], "tests": 5, "failed": ["T.new"], "statements": 100,
             "covered": 60, "files": {"models/x.py": "3-5"}},
       "b": {"loc": 5, "coverage": NOT_INSTALLABLE, "depends": ["a"], "note": "install failed"},
       "c": {"loc": 3, "coverage": 100, "depends": [], "tests": 0, "failed": [], "statements": 300, "covered": 300},
       "new": {"loc": 3, "coverage": None, "depends": []}}


def test_status_and_summary():
    assert [report.status(NEW[n]) for n in ("a", "b", "c", "new")] == ["failing", "not_installable", "no_tests", "not_measured"]
    summary = report.summarize(NEW)
    assert summary == {"addons": 4, "loc": 26, "measured": 3, "coverage": 90.0,  # 360 / 400: weighted by size
                       "tests": 5, "failed": 1, "not_installable": 1, "no_tests": 1, "enterprise": None,
                       "security": None,  # a state made before the security review
                       "coverage_whole": None, "failed_whole": None, "not_installable_whole": None}  # nor whole
    assert report.summarize({})["coverage"] is None
    # whole: all the addons together, weighted by size too
    whole = {"a": {**NEW["a"], "whole": {"coverage": 75, "statements": 100, "covered": 75, "failed": ["T.w"]}},
             "c": {**NEW["c"], "whole": {"coverage": NOT_INSTALLABLE, "statements": 300, "covered": 0, "failed": []}}}
    assert {k: v for k, v in report.summarize(whole).items() if k.endswith("_whole")} == {
        "coverage_whole": 18.8, "failed_whole": 1, "not_installable_whole": 1}
    assert report.status(whole["c"]) == "failing"  # installs alone, not with all the addons


def test_enterprise_dependencies(tmp_path):
    (tmp_path / "ent" / "web_studio").mkdir(parents=True)
    (tmp_path / "ent" / "web_studio" / "__manifest__.py").write_text("{'license': 'OEEL-1'}")
    conf = {"profiles": {"17": {"enterprise": str(tmp_path / "ent")}, "19": {"enterprise": str(tmp_path / "missing")}}}
    assert codebase.enterprise_modules(conf) == {"web_studio"}
    assert codebase.enterprise_modules({"profiles": {"17": {}}}) is None  # no enterprise folder: not checked

    old = {"a": {"depends": ["web_studio"], "enterprise": []}, "b": {"depends": ["a"], "enterprise": []}}
    new = {"a": {"depends": ["web_studio"], "enterprise": ["web_studio"]}, "b": {"depends": ["a"], "enterprise": []},
           "c": {"depends": [], "enterprise": []}}
    assert report.enterprise_dependencies(new) == {"a": {"web_studio": []}, "b": {"web_studio": ["a"]}}  # b: through a
    assert report.summarize(new)["enterprise"] == 1  # direct dependencies only
    assert report.compute_diff(old, new)["enterprise_added"] == [("a", ["web_studio"])]
    never_checked = {"a": {"depends": ["web_studio"]}}
    assert report.compute_diff(never_checked, new)["enterprise_added"] == []  # first check: not a change
    html = report_html.render(new, report.summarize(new), None, None, None, [], [], {}, {"generated_at": "2026-01-01T10:00:00"})
    # no section of its own (the user, 2026-12-25): the modules in the tile, each addon's in its line, a filter
    for expected in ('<div class="sub">addons using web_studio</div>', "web_studio (direct)", "web_studio (through a)",
                     "Needs Odoo enterprise"):
        assert expected in html
    assert "Dependencies on Odoo enterprise" not in html
    many = report_html._tiles(report.summarize(new), None, [], [f"module_{n}" for n in range(9)])
    assert "addons using 9 modules" in many and "The modules: module_0, module_1" in many  # all of them in the tooltip


def test_problem_with_all_the_addons_is_failing():
    entry = {"coverage": 70, "tests": 2, "failed": [], "whole": {"coverage": NOT_INSTALLABLE, "note": "install failed (x)"}}
    other = {"coverage": 80, "tests": 2, "failed": [], "whole": {"coverage": 90, "tests": 2, "failed": ["T.with_a"]}}
    assert report.status(entry) == report.status(other) == "failing"
    state = {"a": {**entry, "loc": 1, "depends": []}, "b": {**other, "loc": 1, "depends": ["a"]}}
    page = report_html.render(state, report.summarize({}), None, None, None, [], [], {},
                              {"generated_at": "2026-01-01T10:00:00",
                               "standard_tests": {"date": "2026-01-01T10:00:00",
                                                  "modules": {"sale": {"tests": 40, "failed": ["TestSale.test_a"]}}}})
    for expected in ("cannot be installed with all the addons (install failed (x))", "Tests of the standard modules",
                     "with all the addons (whole): <code>T.with_a</code>", "Failing only with all the addons (whole)",
                     "<b>✔</b>2 passed</span><span class=\"whole bad\"", ">whole: 1 failed</span>", ">whole: not installable</span>",
                     "80%</span><span class=\"whole\" title=\"With all the addons installed and tested together\">whole 90%</span>",
                     "40 tests in 1 standard module,", "TestSale.test_a", "(standard module, with your addons)"):
        assert expected in page


def test_compute_diff():
    diff = report.compute_diff(OLD, NEW)
    assert diff["added"] == ["c", "new"] and diff["removed"] == ["gone"]
    assert diff["could_to_cant"] == ["b"]
    assert diff["metrics_changed"] == [("a", 5, 10, 50, 60)]
    assert diff["newly_failing"] == [("a", ["T.new"])] and diff["fixed"] == [("a", ["T.old"])]
    assert diff["deps_changed"] == [("a", ["sale"], []), ("b", ["a"], [])]
    assert diff["not_comparable"] == []


def test_compute_diff_compares_only_measures_taken_the_same_way():
    old = {"a": {"loc": 10, "coverage": 80, "failed": [], "coverage_rules": 5, "odoo": 19},
           "b": {"loc": 10, "coverage": 50, "failed": ["T.x"], "coverage_rules": 6, "odoo": 19},
           "c": {"loc": 10, "coverage": 70, "failed": [], "coverage_rules": 6, "odoo": 17}}
    new = {"a": {"loc": 12, "coverage": 60, "failed": ["T.y"], "coverage_rules": 6, "odoo": 19},  # another version of jsa
           "b": {"loc": 10, "coverage": 55, "failed": [], "coverage_rules": 6, "odoo": 19},
           "c": {"loc": 10, "coverage": NOT_INSTALLABLE, "failed": [], "coverage_rules": 6, "odoo": 19}}  # another Odoo
    diff = report.compute_diff(old, new)
    assert diff["not_comparable"] == ["a"]  # another Odoo version compares (c), measures of other rules do not (a)
    assert diff["metrics_changed"] == [("a", 2, None, 80, 60), ("b", 0, 5, 50, 55)]  # a: its lines only, not its coverage
    assert diff["newly_failing"] == [] and diff["fixed"] == [("b", ["T.x"])] and diff["could_to_cant"] == ["c"]
    page = report_html._attention(new, report.summarize(new), report.summarize(old), diff, "2026-10-25T10:00:00")
    assert '<span class="tag">new</span><strong>c</strong>: could not be installed' in page  # not installable anymore
    # a: measured by another version of jsa, not compared: failing, but not said new; no coverage down
    assert "Coverage down" not in page and "<code>T.y</code>" in page and '<span class="tag">new</span><code>T.y</code>' not in page
    assert "1 test fixed (b)" in page and "since the report of 2026-10-25 10:00" in page


def test_dot_with_and_without_standard_modules():
    deps = {"a": ["base", "sale"], "b": ["a"]}
    custom, everything = report.build_dot({"a": 10, "b": 5}, deps), report.build_dot({"a": 10, "b": 5}, deps, with_standard=True)
    assert '"b" -> "a";' in custom and '"sale"' not in custom
    assert '"a" -> "sale";' in everything and '"sale" [shape=box' in everything


def test_duplicate_links():
    # a -> b -> c: the link a -> c adds nothing to the picture, and so does a -> sale (a -> b -> sale)
    deps = {"a": ["b", "c", "sale"], "b": ["c", "sale"], "c": ["base"], "d": ["c", "account"]}
    assert report.duplicate_links(deps) == {("a", "c"), ("a", "sale")}
    # longer paths count too: x -> y -> z -> w makes x -> w a duplicate
    assert report.duplicate_links({"x": ["y", "w"], "y": ["z"], "z": ["w"]}) == {("x", "w")}
    # the dependencies of the standard modules are not drawn: sale -> account does not make a -> account a duplicate
    assert report.duplicate_links({"a": ["sale", "account"]}) == set()
    # a loop between addons (not installable, but drawn): what is reachable stays reachable
    looped = {"p": ["q", "r"], "q": ["p", "r"]}
    duplicates = report.duplicate_links(looped)
    assert len(duplicates) == 1 and duplicates <= {("p", "r"), ("q", "r")}


def test_dot_hides_or_dots_the_duplicate_links():
    deps, loc = {"a": ["b", "c"], "b": ["c"], "c": []}, {"a": 1, "b": 1, "c": 1}
    duplicates = report.duplicate_links(deps)
    hidden = report.build_dot(loc, deps, duplicates=duplicates)
    shown = report.build_dot(loc, deps, duplicates=duplicates, show_duplicates=True)
    assert '"a" -> "c"' not in hidden and '"a" -> "b";' in hidden and '"b" -> "c";' in hidden
    assert '"a" -> "c" [style=dotted];' in shown and '"a" -> "b";' in shown
    page = report_html.render({}, report.summarize({}), None, None, None, [], [],
                              {"custom": "<svg>1</svg>", "all": "<svg>2</svg>", "custom_dup": "<svg>3</svg>",
                               "all_dup": "<svg>4</svg>", "duplicates": ["a->c"]}, {"generated_at": "2026-01-01T10:00:00"})
    for expected in ('id="graph-custom"><svg>1', 'id="graph-all-dup"><svg>4', 'id="dup"', '"duplicates": ["a->c"]'):
        assert expected in page


def test_one_trend_of_the_recorded_commits_two_lines(tmp_path):
    run = lambda day, version, coverage, whole, **more: {"commit": f"{day:040d}", "code_date": f"2026-10-{day:02d}T10:00",
                                                         "date": "2026-11-27T10:00", "odoo": version, "coverage": coverage,
                                                         "coverage_whole": whole, "failed": 1, "failed_whole": 2,
                                                         "not_installable": 0, "loc": 100, **more}
    runs = [run(5, 19, 61.0, 72.0), run(1, 17, 50.0, 55.0), run(4, 19, 60.0, 70.0)]  # in any order: by their date
    page = report_html._trend(runs, hidden=2)
    assert "<select" not in page and "series" not in page  # one trend
    assert '<span class="psum">3 commits recorded, from 2026-10-01 to 2026-10-05 (2 recorded in other branches not shown)' in page
    coverage = page[page.index('data-chart="coverage"'):page.index('data-chart="loc"')]
    zoomed = coverage[:coverage.index('class="chart full"')]  # each chart drawn twice: zoomed (shown) and from 0
    assert zoomed.count('class="dot"') == 3 and zoomed.count('class="dot l1"') == 3  # per module, whole (dashed)
    assert zoomed.count("<polyline") == 2 and '<polyline class="l1"' in zoomed
    assert '<span class="tnow">61%</span><span class="tnote">whole 72%</span>' in coverage  # the last values
    assert '<span class="lines"><span><i></i>per module</span><span><i class="l1"></i>whole</span></span>' in coverage
    assert f"<title>2026-10-04 10:00 · {'0' * 36}0004 · Odoo 19 (measured 2026-11-27): per module 60%, whole 70%</title>" \
        .replace(f"{'0' * 36}0004", f"{4:040d}"[:9]) in zoomed  # its commit, both values in its tooltip
    assert "<title>Odoo 17 → 19</title>" in coverage  # every Odoo version on the same curve, a line where it changes
    loc = page[page.index('data-chart="loc"'):page.index('data-chart="failed"')]
    assert '<span class="lines">' not in loc and loc.count("<polyline") == 2  # one line (drawn twice: zoomed, from 0)
    one = report_html._trend([run(1, 19, 70.0, 75.0)])
    assert '<span class="psum">1 commit recorded</span>' in one and "<code>jsa backfill</code>" in one  # how to record
    release = tmp_path / "odoo" / "release.py"
    release.parent.mkdir()
    release.write_text("version_info = (19, 0, 0, FINAL, 0, '')\n")
    assert odoo.major_version({"odoo_root": str(tmp_path)}) == 19
    release.write_text("version_info = ('saas~18', 3, 0, 'final', 0, '')\n")
    assert odoo.major_version({"odoo_root": str(tmp_path)}) == 18
    assert odoo.major_version({"odoo_root": str(tmp_path / "nowhere")}) is None


def test_the_trend_shows_the_recorded_commits_of_the_branch(tmp_path):
    record = lambda commit, day, coverage: {"commit": commit, "code_date": f"2026-10-{day:02d}T10:00", "coverage": coverage,
                                            "coverage_whole": coverage, "loc": 10, "failed": 0, "not_installable": 0}
    for run in (record("a" * 40, 1, 50.0), record("b" * 40, 2, 55.0), record("f" * 40, 3, 90.0)):
        report.save_run(tmp_path, run)
    (tmp_path / "backfill.toml").write_text('[[events]]\ndate = "2026-10-02T09:00"\nevent = "Release 2.0"\n')
    branch = {"branch": "main", "commit": "b" * 40, "date": "2026-10-02T10:00:00", "dirty": False, "commits": {"a" * 40, "b" * 40}}
    from jsa.core import config
    old_toolbox, old_project = config.TOOLBOX_DIR, config.PROJECT_DIR
    config.TOOLBOX_DIR, config.PROJECT_DIR = tmp_path, None
    try:
        report.write_reports({"x": 10}, {"x": []}, {"x": Result(80, tests=1, statements=10, covered=8)}, tmp_path,
                             run={"profile": "19"}, branch=branch)
    finally:
        config.TOOLBOX_DIR, config.PROJECT_DIR = old_toolbox, old_project
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert '<p class="meta small">branch <strong>main</strong> · commit bbbbbbbbb of 2026-10-02 10:00</p>' in page
    # after the dependency graph, open, not folding (the user, 2026-12-25)
    assert page.index("<h2>Addons") < page.index("<h2>Dependency graph</h2>") < page.index('<section id="trends">')
    trend = page[page.index('<section id="trends">'):page.index("<footer>")]
    assert "2 commits recorded" in trend and "(1 recorded in other branches not shown)" in trend  # f... is elsewhere
    assert "<title>Release 2.0</title>" in trend  # the events of backfill.toml
    # the tiles: compared with the most recent recorded commit, not with the commit of the code itself (the same code)
    assert 'title="Compared with the most recent recorded commit">+30.0 pts since last run' in page


def test_a_chart_of_two_lines_keeps_their_last_labels_apart():
    chart = report_html.line_chart("Coverage", [("a", (60.0, 60.5)), ("b", (61.0, 61.0))], "%", 100, True,
                                   names=report_html.LINES)
    ys = [float(part.split('y="')[1].split('"')[0]) for part in chart.split('<text class="last')[1:]]
    assert len(ys) == 2 and abs(ys[0] - ys[1]) >= 13


def test_tiles_compare_the_measures_with_the_most_recent_recorded_commit():
    run = lambda day, coverage, failed, loc, **more: {"commit": f"{day:040d}", "code_date": f"2026-10-{day:02d}T10:00",
                                                      "odoo": 19, "coverage": coverage, "failed": failed,
                                                      "not_installable": 0, "no_tests": 0, "addons": 2, "loc": loc, **more}
    # recorded in any order: the most recent commit is what the measures compare with
    runs = [run(20, 40.0, 2, 100, coverage_whole=50.0, failed_whole=3, not_installable_whole=0),
            run(5, 10.0, 9, 100, coverage_whole=10.0, failed_whole=9, not_installable_whole=5)]
    summary = {**run(27, 43.0, 1, 110, coverage_whole=52.5, failed_whole=1, not_installable_whole=1), "tests": 9,
               "measured": 2, "enterprise": None}
    previous_report = run(26, 40.0, 2, 100)
    tiles_of = lambda page: page[page.index('<div class="tiles">'):page.index('</div></div>', page.index('Enterprise dependencies'))]
    tiles = tiles_of(report_html.render({}, summary, previous_report, None, None, runs, [], {},
                                        {"generated_at": "2026-10-27T10:00:00", "measured": True, "profile": "19", "odoo": 19}))
    # per module in the value, whole under it; the change in a few words, what it is compared with in its tooltip
    previous = '<span title="Compared with the most recent recorded commit">'
    assert f'{previous}+3.0 pts since last run</span>' in tiles
    assert f'whole: 52% ({previous}+2.5 pts</span>)' in tiles
    assert f'1 failed ({previous}-1</span>)' in tiles and f'whole: 1 failed ({previous}-2</span>)' in tiles
    assert f'whole: 1 ({previous}+1</span>)' in tiles  # not installable with all the addons
    assert '<span title="Compared with the previous report">+10 since last run</span>' in tiles  # lines of code
    assert tiles.count('class="tile"') == 6  # one row (no tile for the addons without tests: a trend chart has them)
    assert "without tests" not in tiles and 'title="Branch coverage of the code inside functions, per module' in tiles
    # at most two lines under each value
    assert all(tile.count('class="sub"') <= 2 for tile in tiles.split('class="tile"'))
    # a report that measured nothing compares no measure
    tiles = tiles_of(report_html.render({}, summary, previous_report, None, None, runs, [], {}, {"generated_at": "2026-10-25T10:00:00"}))
    assert "pts since" not in tiles and "+10 since last run" in tiles


def _run(day, coverage, loc, todo=None, **more):
    line = {"date": f"2026-10-{day:02d}T10:00:00", "odoo": 19, "coverage": coverage, "loc": loc,
            "tests": 100 + day, "failed": 1, "not_installable": 0, "no_tests": 2, "addons": 10, "enterprise": None, **more}
    return {**line, "measures": {"TODO": todo}} if todo is not None else line


def test_trend_charts_one_under_the_other_coverage_and_lines_of_code_open():
    runs = [_run(1, 60.0, 12000, todo=40), _run(3, 62.0, 12480, todo=31)]
    events = [{"date": "2026-10-02", "event": "Release 2.0"}, {"date": "2026-09-01", "event": "Before the first run"}]
    page = report_html._trend(runs, events, ["TODO", "Not recorded yet"])
    order = [page.index(f'data-chart="{key}"') for key in ("coverage", "loc", "tests", "failed", "not_installable",
                                                           "no_tests", "addons", "m0", "m1")]
    assert order == sorted(order)
    assert 'data-chart="coverage" open>' in page and 'data-chart="loc" open>' in page
    assert 'data-chart="tests">' in page and 'data-chart="failed">' in page and 'data-chart="m0">' in page  # folded
    assert 'data-chart="enterprise"' not in page  # never measured: no chart
    assert '<span class="tname">Lines of code</span><span class="tnow">12,480</span></summary>' in page  # the last value only
    assert "since" not in page
    assert "counted on the recorded commits by the next jsa backfill" in page[page.index('data-chart="m1"'):]
    # the event between the two runs is drawn on every chart, the one before the first run is not
    # (each chart is drawn twice: zoomed on its values, and from 0)
    assert page.count("<title>Release 2.0</title>") == 16 and "Before the first run" not in page
    assert report_html.event_positions([report.parse_date("2026-10-01"), report.parse_date("2026-10-03")],
                                       [{"date": "2026-10-02", "event": "x"}, {"date": "2026-10-03", "event": "y"}]) == [(0.5, "x"), (1.0, "y")]


def test_charts_shown_and_unfolded_chosen_in_config(capsys):
    measures = codebase.measures_from_config({"report": {"measures": [{"label": "TODO", "pattern": "TODO"}]}})
    choose = lambda report: codebase.trends_from_config({"report": report}, measures)
    assert choose({}) == {}  # nothing set: the default
    runs = [_run(1, 60.0, 12000, todo=40), _run(3, 62.0, 12480, todo=31)]
    order = lambda page: sorted((key for key in ("m0", "coverage", "failed", "tests", "loc") if f'data-chart="{key}"' in page),
                                key=lambda key: page.index(f'data-chart="{key}"'))
    choice = choose({"trends": ["tests", "TODO", "coverage", "failed"], "trends_open": ["failed", "TODO"]})
    page = report_html._trend(runs, measures=["TODO"], choice=choice)
    # the unfolded first, in the order of trends_open; then the folded, in the order of trends
    assert order(page) == ["failed", "m0", "tests", "coverage"]
    assert 'data-chart="loc"' not in page  # not listed: not shown
    assert 'data-chart="m0" open>' in page and 'data-chart="failed" open>' in page and 'data-chart="coverage">' in page
    page = report_html._trend(runs, measures=["TODO"], choice=choose({"trends": ["failed", "TODO", "loc", "coverage"]}))
    assert order(page) == ["coverage", "loc", "failed", "m0"]  # the default unfolded ones (coverage, loc) first
    # only trends_open set: every chart shown, these unfolded
    page = report_html._trend([_run(1, 60.0, 12000), _run(3, 62.0, 12480)], choice=choose({"trends_open": ["tests"]}))
    assert 'data-chart="tests" open>' in page and 'data-chart="coverage">' in page and 'data-chart="loc">' in page
    assert report_html._trend([_run(1, 60.0, 12000), _run(3, 62.0, 12480)], choice={"trends": []}) == ""
    for wrong, why in (({"trends": ["coverag"]}, "no chart named 'coverag'. The charts: coverage, mutation, loc,"),
                       ({"trends_open": "coverage"}, "trends_open must be a list of chart names"),
                       ({"trend": ["coverage"]}, "has the key(s) trend, which do not exist"),
                       ({"trends": ["coverage"], "trends_open": ["loc"]}, "trends_open lists 'loc', which trends does not show")):
        with pytest.raises(typer.Exit):
            choose(wrong)
        assert why in capsys.readouterr().out
    with pytest.raises(typer.Exit):  # a measure named like a chart of jsa
        codebase.measures_from_config({"report": {"measures": [{"label": "loc", "pattern": "x"}]}})


def test_trend_in_the_order_of_the_code_measured():
    # old commits measured today, newest first: each run is placed at the date of its code
    runs = [_run(20, 70.0, 13000), _run(21, 50.0, 10000, code_date="2025-11-15T09:00:00"),
            _run(22, 60.0, 11500, code_date="2026-05-10T17:30:00")]
    page = report_html._trend(runs, [{"date": "2026-01-01", "event": "Release 2.0"}])
    loc = page[page.index('data-chart="loc"'):page.index('data-chart="tests"')]
    assert '<polyline points="48.0,' in loc
    ys = [float(p.split(",")[1]) for p in loc.split('<polyline points="')[1].split('"')[0].split()]
    assert ys[0] > ys[1] > ys[2]  # 10,000 then 11,500 then 13,000 lines: going up
    assert ">2025-11-15 09:00<" in loc and ">2026-10-20 10:00<" in loc  # the x axis: from the oldest code to the newest
    assert "<title>2025-11-15 09:00 · Odoo 19 (measured 2026-10-21): 10,000</title>" in loc
    assert "<title>Release 2.0</title>" in loc  # between the code of November and the code of May


def test_date_of_the_code_measured(tmp_path):
    repo = tmp_path / "addons"
    repo.mkdir()
    git = lambda *args, **env: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                                             capture_output=True, text=True, env={**os.environ, **env}, check=True)
    assert codebase.code_date([repo]) is None  # not in git
    git("init", "-q")
    (repo / "a.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-q", "-m", "old", GIT_COMMITTER_DATE="2025-11-15T09:00:00+00:00", GIT_AUTHOR_DATE="2025-11-15T09:00:00+00:00")
    expected = datetime(2025, 11, 15, 9, tzinfo=timezone.utc).astimezone().replace(tzinfo=None).isoformat()
    assert codebase.code_date([repo]) == expected
    (repo / "a.py").write_text("x = 2\n")
    assert codebase.code_date([repo]) is None  # uncommitted changes: the date of the run


def test_zoomed_axis_for_lines_of_code():
    assert report_html.zoomed_axis([12000, 12480]) == (12000, 12500, 250)
    low, high, _ = report_html.zoomed_axis([500, 500])  # a flat line: a narrow band around it
    assert low <= 500 < high
    assert report_html.axis_number(12250) == "12.25k" and report_html.axis_number(9950) == "9,950"
    chart = report_html.line_chart("Lines of code", [("a", 12000), ("b", 12480)], zoom=True)
    assert ">12k<" in chart and ">12.5k<" in chart and ">0<" not in chart and ">12,480<" in chart
    assert ">0<" in report_html.line_chart("Failed tests", [("a", 3), ("b", 1)])  # counts start at 0


def test_every_chart_zoomed_at_first_its_axis_from_0_one_click_away():
    page = report_html._trend([_run(1, 80.0, 12000), _run(3, 82.0, 12480)])
    coverage = page[page.index('data-chart="coverage"'):page.index('data-chart="loc"')]
    zoomed = coverage[coverage.index('class="chart zoomed"'):coverage.index('class="chart full"')]
    full = coverage[coverage.index('class="chart full"'):]
    assert ">80%<" in zoomed and ">82%<" in zoomed and ">0%<" not in zoomed  # 80% -> 82% shows
    assert ">0%<" in full and ">100%<" in full
    assert '<button type="button" class="axis"' in coverage and ">Axis from 0</button>" in coverage
    assert "details.trend svg.full,details.trend.from0 svg.zoomed{display:none}" in report_html.CSS
    low, high, _ = report_html.zoomed_axis([99.2, 99.9])
    assert 99 <= low and high <= 100  # a coverage near 100% never gets an axis above 100%


def test_the_time_a_test_may_take(capsys):
    assert codebase.test_timeout({}) == 10  # minutes, by default
    assert codebase.test_timeout({"codebase": {"test_timeout": 2.5}}) == 2.5
    for wrong in (0, -1, "10", True):
        with pytest.raises(typer.Exit):
            codebase.test_timeout({"codebase": {"test_timeout": wrong}})
        assert "test_timeout is the minutes a test may take" in capsys.readouterr().out
    # written at the end of the file, after another [table]: it belongs to that table, and is not read
    misplaced = {"codebase": {"addons_roots": []}, "profiles": {"19": {"python": "x", "test_timeout": 1}}}
    assert codebase.test_timeout(misplaced, warn=True) == 10
    assert "test_timeout is in [profiles.19], where it is not read: put it under [codebase]" in capsys.readouterr().out
    assert codebase.test_timeout({"codebase": {"test_timeout": 1}}, warn=True) == 1 and capsys.readouterr().out == ""


def test_measures_of_config_counted_in_the_code(tmp_path, capsys):
    addon = make_addon(tmp_path, "my_addon")
    (addon / "models" / "a.py").write_text("# TODO one\nx = 1  # TODO two\n")
    (addon / "views.xml").write_text("<!-- TODO three -->")
    (addon / "tests").mkdir()
    (addon / "tests" / "test_a.py").write_text("# TODO not counted: tests are not code\n")
    measures = codebase.measures_from_config({"report": {"measures": [
        {"label": "TODO", "pattern": r"\bTODO\b"}, {"label": "TODO in python", "pattern": "^# TODO", "files": ["*.py"]}]}})
    assert codebase.count_measures({"my_addon": addon}, measures) == {"TODO": 3, "TODO in python": 1}
    assert codebase.count_measures({"my_addon": addon}, []) == {}
    for wrong, why in (({"label": "x", "pattern": "("}, "not a valid regular expression"),
                       ({"label": "x", "regex": "a"}, "regex, which do not exist"),
                       ({"label": "x"}, "needs a label and a pattern"),
                       ({"label": "x", "pattern": "a", "files": "*.py"}, None)):
        try:
            codebase.measures_from_config({"report": {"measures": [wrong]}})
            assert why is None
        except typer.Exit:
            assert why in capsys.readouterr().out
    with pytest.raises(typer.Exit):
        codebase.measures_from_config({"report": {"measures": [{"label": "x", "pattern": "a"}, {"label": "x", "pattern": "b"}]}})


def test_state_history_and_report_files(tmp_path):
    assert report.load_state(tmp_path) == ({}, None)  # no previous run
    results = {"a": Result(60, tests=5, failed=["T.new"], statements=100, covered=60, files={"models/x.py": "3-5"}), "new": None}
    for _ in range(2):  # measured twice: nothing recorded in the history (only jsa backfill records)
        record = report.write_reports({"a": 15, "new": 3}, {"a": ["base"], "new": []}, results, tmp_path,
                                      run={"profile": "17"}, measures={"TODO comments": 4})
    assert record["measures"] == {"TODO comments": 4} and record["coverage"] == 60.0 and record["profile"] == "17"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ai", "report.html", "state.json"]
    assert report.write_reports({"a": 15}, {"a": []}, {"a": None}, tmp_path / "other") is None  # nothing measured
    state, _ = report.load_state(tmp_path)
    assert state["a"]["failed"] == ["T.new"] and state["new"]["coverage"] is None
    assert Result.from_state(state["a"]) == results["a"]
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    for expected in ("Needs attention", "T.new", "models/x.py", "3-5", "60%", "Not measured",
                     '<h2>Trend of the recorded commits</h2><span class="psum">no commit recorded yet</span>'):
        assert expected in html


def test_a_change_in_a_low_level_addon_keeps_the_values_of_those_above(tmp_path, monkeypatch, capsys):
    # the user, 2026-12-30: "un petit changement sur un module bas niveau": the graph lost every addon above it
    roots, out, calls = tmp_path / "addons", tmp_path / "out", []
    low, top = make_addon(roots, "low"), make_addon(roots, "top", "{'depends': ['low']}")
    make_addon(roots, "alone")
    (low / "tests").mkdir()

    def measure(addons, graph, profile, mode, log_file, **options):
        calls.append((mode, sorted(addons)))
        return {name: Result(60 if mode == "isolated" else 80, tests=2, statements=10, covered=6) for name in addons}, None

    monkeypatch.setattr(codebase.coverage, "measure", measure)
    monkeypatch.setattr(codebase.odoo, "source_version", lambda profile: "odoo-commit")
    monkeypatch.setattr(codebase.odoo, "major_version", lambda profile: 19)
    monkeypatch.setattr(codebase, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    conf = {"codebase": {"addons_roots": [str(roots)]}}
    report_only = lambda: codebase.analyse(conf, [roots], out) or report.load_state(out)[0]
    run = lambda **options: codebase.analyse(conf, [roots], out, "19", {"python": "python"}, **options)
    page = lambda: (out / "report.html").read_text(encoding="utf-8")
    everything = [("isolated", ["alone", "low", "top"]), ("whole", ["alone", "low", "top"])]
    run()
    assert calls == everything
    # measured by jsa 0.59 or older: the first report, made while nothing changed, records what is needed
    raw = json.loads((out / "state.json").read_text(encoding="utf-8"))
    for entry in raw["addons"].values():
        del entry["own"], entry["needs"]
    (out / "state.json").write_text(json.dumps(raw))
    report_only()
    # only a test of low: top is still exact, not measured again (whole: any change runs it again)
    (low / "tests" / "test_a.py").write_text("a = 1\n")
    state = report_only()
    assert state["low"]["coverage"] is None and state["top"]["coverage"] == 60 and "older" not in state["top"]
    assert "marked ≈" not in page()
    calls.clear()
    run()
    assert calls == [("isolated", ["low"]), ("whole", ["alone", "low", "top"])]
    # the code of low: top keeps its values, marked, also when the report is made again
    (low / "models" / "x.py").write_text("a = 1\n")
    capsys.readouterr()
    report_only()
    state = report_only()
    assert state["low"]["coverage"] is None and (state["top"]["coverage"], state["top"]["whole"]["coverage"]) == (60, 80)
    assert state["top"]["older"] and "older" not in state["alone"]
    assert "≈ 1 addon measured before a change in an addon they depend on: their last values are shown, marked ≈" in capsys.readouterr().out
    assert "1 addon marked ≈" in page() and page().count(report_html.OLDER) == 2  # its coverage and its tests
    assert "≈ Its tests were run before a change in an addon it depends on" in page()
    text = (out / "ai" / "addons" / "top.md").read_text(encoding="utf-8")
    assert "- ≈ Its coverage and tests were measured before a change" in text
    assert "| top | ≈ 60% | ≈ 80% |" in (out / "ai" / "summary.md").read_text(encoding="utf-8")
    # --changed: low only, not the whole run; top is still marked, nothing says that the coverage went down
    calls.clear()
    run(changed_only=True)
    state = report.load_state(out)[0]
    assert calls == [("isolated", ["low"])] and state["low"]["coverage"] == 60 and "whole" not in state["low"]
    assert state["top"]["older"] and state["top"]["whole"]["coverage"] == 80 and "Coverage down" not in page()
    assert "coverage of the addons that changed measured per module" in page()
    calls.clear()
    assert run(changed_only=True) is None and calls == []
    # without it: exact again
    run()
    assert calls == [("isolated", ["top"]), ("whole", ["alone", "low", "top"])]
    assert "older" not in report.load_state(out)[0]["top"] and "marked ≈" not in page()
    # the change undone: the values of top were those of that code
    (low / "models" / "x.py").write_text("a = 2\n")
    assert report_only()["top"]["older"]
    (low / "models" / "x.py").write_text("a = 1\n")
    state = report_only()
    assert "older" not in state["top"] and state["low"]["coverage"] == 60
    # --changed on an addon nothing depends on, then everything: only the whole run was missing
    (top / "models" / "x.py").write_text("a = 1\n")
    run(changed_only=True)
    calls.clear()
    run()
    assert calls == [("whole", ["alone", "low", "top"])]


def test_coverage_color_is_continuous():
    colors = [report_html.coverage_color(c) for c in (0, 50, 80, 100)]
    assert colors == ["hsl(0,55%,58%)", "hsl(60,55%,58%)", "hsl(96,55%,58%)", "hsl(120,55%,58%)"]  # 80% is not 100%


def test_structure_measures_per_module_then_whole(tmp_path, monkeypatch, capsys):
    roots, out = tmp_path / "addons", tmp_path / "out"
    make_addon(roots, "a")
    make_addon(roots, "b", "{'depends': ['a']}")
    calls = []

    def measure(addons, graph, profile, mode, log_file, **options):
        calls.append((mode, sorted(addons), options.get("all_or_nothing", False)))
        if mode == "isolated":
            return {name: Result(60, tests=2, statements=10, covered=6, files={"m.py": "3"}) for name in addons}, None
        if options.get("all_or_nothing"):  # one addon does not install: none of them together
            return {name: Result(NOT_INSTALLABLE, note="not tested: a failed to install (all or nothing)") for name in addons}, None
        found = {"a": Result(80, tests=2, statements=10, covered=8),
                 "b": Result(70, tests=2, failed=["T.with_a"], statements=10, covered=7)}
        return {name: found[name] for name in addons}, None

    monkeypatch.setattr(codebase.coverage, "measure", measure)
    monkeypatch.setattr(codebase.coverage, "never_run", lambda addons, profile: {name: 10 for name in addons})
    monkeypatch.setattr(codebase.odoo, "source_version", lambda profile: "odoo-commit")
    monkeypatch.setattr(codebase.odoo, "major_version", lambda profile: 19)
    monkeypatch.setattr(codebase, "standard_depends", lambda profile: {"base": []})
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    conf, profile = {"codebase": {"addons_roots": [str(roots)]}}, {"python": "python"}
    analyse = lambda **options: codebase.analyse(conf, [roots], out, "19", profile, **options)

    run = analyse()
    assert calls == [("isolated", ["a", "b"], False), ("whole", ["a", "b"], False)] and "mode" not in run
    state, _ = report.load_state(out)
    assert state["b"]["coverage"] == 60 and state["b"]["whole"]["failed"] == ["T.with_a"]
    assert "files" not in state["b"]["whole"] and state["b"]["files"] == {"m.py": "3"}  # uncovered lines: per module
    line = run  # what jsa backfill records
    assert (line["coverage"], line["coverage_whole"], line["failed"], line["failed_whole"]) == (60.0, 75.0, 0, 1)
    assert not (out / "runs").exists()  # jsa structure records nothing
    # nothing changed: nothing runs, the whole measure is kept too
    calls.clear()
    assert analyse() is None and calls == [] and report.load_state(out)[0]["b"]["whole"]["coverage"] == 70
    # b changed: measured again alone, the whole run again (the addons interact)
    (roots / "b" / "models" / "x.py").write_text("x = 1\n")
    capsys.readouterr()
    analyse()
    assert calls == [("isolated", ["b"], False), ("whole", ["a", "b"], False)]
    assert ("📊 Coverage, 2 addons: 1 up to date, 1 to measure\n   changed: b\n"
            in capsys.readouterr().out)
    # a report without -c keeps both measures of the unchanged addons
    codebase.analyse(conf, [roots], out)
    assert report.load_state(out)[0]["a"]["whole"]["coverage"] == 80
    # another branch: b differs, c is new; without -c, b's measure is kept, not shown. Back: shown again, nothing runs
    calls.clear()
    (roots / "b" / "models" / "x.py").write_text("x = 2\n")
    codebase.analyse(conf, [roots], out)
    codebase.analyse(conf, [roots], out)  # made twice there (jsa mutation makes it too): still kept
    state, page = report.load_state(out)[0], (out / "report.html").read_text(encoding="utf-8")
    assert state["b"]["coverage"] is None and "whole" not in state["b"] and state["a"]["coverage"] == 60
    assert "<b>–</b>out of date</span>" in page and "coverage out of date (its code changed since)" in page
    assert report.load_state(out, "kept")[0]["b"]["coverage"] == 60
    (roots / "b" / "models" / "x.py").write_text("x = 1\n")
    codebase.analyse(conf, [roots], out)
    state = report.load_state(out)[0]
    assert (state["b"]["coverage"], state["b"]["whole"]["coverage"]) == (60, 70) and report.load_state(out, "kept")[0] == {}
    assert "<b>–</b>out of date</span>" not in (out / "report.html").read_text(encoding="utf-8")
    assert analyse() is None and calls == []
    # a branch without b: its measure kept too; there, a is up to date but the addons together are not the same ones
    (roots / "b").rename(tmp_path / "b")
    analyse()
    assert calls == [("whole", ["a"], False)] and list(report.load_state(out, "kept")[0]) == ["b"]
    said = capsys.readouterr().out
    assert "not the whole run (an addon was added, removed or measured with --changed since): measured whole again" in said
    assert "nothing to measure" not in said.split("Coverage: each addon is up to date")[1]
    (tmp_path / "b").rename(roots / "b")
    calls.clear()
    analyse()  # b alone up to date; together again: a's whole was measured without b
    assert calls == [("whole", ["a", "b"], False)] and report.load_state(out)[0]["b"]["coverage"] == 60
    # --force: also those up to date
    calls.clear()
    capsys.readouterr()
    analyse(force=True)
    assert calls == [("isolated", ["a", "b"], False), ("whole", ["a", "b"], False)]
    assert "   up to date, measured again anyway (--force): all of them" in capsys.readouterr().out
    # all or nothing (jsa backfill): nothing installs together, whole counts as 0%, the measures per module stay
    calls.clear()
    line = analyse(force=True, all_or_nothing=True)
    assert calls == [("isolated", ["a", "b"], False), ("whole", ["a", "b"], True)]
    assert (line["coverage"], line["coverage_whole"], line["not_installable_whole"]) == (60.0, 0.0, 2)


def test_needs_attention_says_what_got_worse_first(tmp_path):
    entry = lambda coverage, failed=(), **more: {"loc": 10, "depends": [], "coverage": coverage, "tests": 3,
                                                  "failed": list(failed), "coverage_rules": 6, **more}
    still = {"coverage": NOT_INSTALLABLE, "note": "x", "loc": 1, "depends": [], "coverage_rules": 6}
    old = {"a": entry(80, ["T.old"]), "b": entry(60), "gone": entry(50), "x": still,
           "w": entry(70, whole={"coverage": 75, "failed": [], "tests": 3})}
    new = {"a": entry(78, ["T.old", "T.new"]), "b": entry(64), "c": {**entry(0), "tests": 0}, "x": still,
           "w": entry(70, whole={"coverage": NOT_INSTALLABLE, "note": "conflicts with b", "failed": []})}
    diff = report.compute_diff(old, new)
    assert diff["whole_could_to_cant"] == ["w"] and diff["newly_failing"] == [("a", ["T.new"])]
    page = report_html._attention(new, report.summarize(new), report.summarize(old), diff, "2026-11-25T10:00:00",
                                  findings=({"eval() or exec()": 2}, 1), survivors={"a": 1},
                                  stale_changes=["0123456789"])
    items = page[page.index("<ul>"):page.index("</ul>")]
    assert items.index("Coverage down") < items.index("<strong>x</strong>: x")  # what is new first, then what still is
    assert '<span class="tag">new</span><code>T.new</code>' in items and "<code>T.old</code>" in items
    assert '<strong>a</strong>: 80% → 78% (<span class="neg">-2 pts</span>)' in items  # coverage down, per addon
    assert '<span class="tag">new</span>cannot be installed with all the addons (conflicts with b)' in items
    assert '<a href="#security">2 new security findings to review</a>: eval() or exec() (2)' in items
    assert '1 new change no test notices: <a href="#addon-a-mutation">a</a> (1)' in items  # its line in the table
    assert "<strong>c</strong>: a new addon without tests" in items
    assert "coverage up: b +4 pts" in page and "1 security finding gone" in page  # what got better, one line
    assert '<section id="attention"><div class="shead"><h2>Needs attention</h2><span class="psum">' \
           '<span class="neg">6 new</span> · 1 still to fix (since the report of 2026-11-25 10:00)</span>' in page
    assert ("1 <code>[[mutation]]</code> line of <code>reviewed.toml</code> matches no change the tests miss anymore"
            in page and "it can go: <code>0123456789</code>" in page)
    calm = report_html._attention({"a": entry(80)}, {}, None, None, None)
    assert '<span class="psum">nothing</span>' in calm and "Nothing needs attention." in calm


def test_a_report_made_again_keeps_saying_what_changed(tmp_path):
    loc, deps = {"a": 10}, {"a": []}
    report.write_reports(loc, deps, {"a": Result(80, tests=2, statements=10, covered=8)}, tmp_path)
    report.write_reports(loc, deps, {"a": Result(70, tests=2, failed=["T.x"], statements=10, covered=7)}, tmp_path)
    tagged = lambda: '<span class="tag">new</span><code>T.x</code>' in (tmp_path / "report.html").read_text(encoding="utf-8")
    assert tagged()
    # made again with nothing changed (jsa mutation, a report without -c): the same comparison, still new
    report.write_reports(loc, deps, {"a": Result(70, tests=2, failed=["T.x"], statements=10, covered=7)}, tmp_path)
    assert tagged() and report.load_state(tmp_path, "baseline")[0]["a"]["coverage"] == 80
    # something changed: compared with the previous report again
    report.write_reports(loc, deps, {"a": Result(72, tests=2, failed=["T.x"], statements=10, covered=7)}, tmp_path)
    assert not tagged()


def test_the_table_says_the_tests_in_one_column():
    state = {"ok": {"coverage": 90, "tests": 4, "failed": [], "loc": 1, "depends": []},
             "bad": {"coverage": 50, "tests": 5, "failed": ["T.a", "T.b"], "loc": 1, "depends": ["ok"], "enterprise": ["helpdesk"]},
             "none": {"coverage": NO_REPORT, "tests": 0, "failed": [], "loc": 1, "depends": []},
             "broken": {"coverage": NOT_INSTALLABLE, "note": "x", "loc": 1, "depends": []}}
    diff = {**report.compute_diff({}, {}), "added": ["none"], "newly_failing": [("bad", ["T.b"])],
            "metrics_changed": [("ok", 0, 3, 87, 90)]}
    table = report_html._table(state, report.enterprise_dependencies(state), diff=diff)
    head = table[table.index("<thead>"):table.index("</thead>")]
    assert [part.split(">", 1)[1].split("<")[0] for part in head.split("<th data-key")[1:]] == [
        "Addon", "Coverage", "Tests", "Lines of code", "Enterprise", "Security"]
    assert "Used by" not in head and "Status" not in head and "Failed" not in head
    assert '<b>⚠</b>2 of 5 failed</span> <span class="neg" title="Failing since the report compared with">+1</span>' in table
    assert '<b>✔</b>4 passed</span>' in table and '<b>○</b>no tests</span>' in table and '<b>✖</b>not installable</span>' in table
    assert '90% <span class="pos" title="Since the report compared with">+3</span>' in table
    assert '<span class="tag">new</span>none' in table and "◆" not in table
    ranks = [int(part.split('"')[1]) for part in table.split('data-tests=')[1:]]
    assert ranks == sorted(ranks)  # not installable, failing (most failures first), no tests, passing


def test_the_x_axis_is_at_scale():
    runs = [_run(1, 60.0, 12000), _run(2, 61.0, 12100), _run(11, 62.0, 12200)]  # one day apart, then nine
    page = report_html._trend(runs, [{"date": "2026-10-06T10:00:00", "event": "Release 2.0"}])
    loc = page[page.index('data-chart="loc"'):page.index('data-chart="tests"')]
    xs = [float(p.split(",")[0]) for p in loc.split('<polyline points="')[1].split('"')[0].split()]
    assert xs == [48.0, 156.0, 1128.0]  # 1 day of 10 = 108 px of 1080: each commit at its date
    event = float(loc.split('<g class="event">')[1].split('x1="')[1].split('"')[0])
    assert event == 588.0  # the 6th: half way between the 1st and the 11th
    assert '<text class="date" x="318.0"' in loc and ">2026-10-03<" in loc  # dates written along the axis
    same = report_html._trend([_run(1, 60.0, 12000), _run(1, 61.0, 12100)])  # the same date: one step per commit
    assert '<polyline points="48.0,' in same and "1128.0," in same and 'class="date"' not in same
    near = report_html._trend([_run(1, 60.0, 12000), _run(3, 61.0, 12100)])  # 2 days: no date between them
    assert 'class="date"' not in near and '<polyline points="48.0,' in near


def test_the_graph_can_color_the_addons_by_their_mutation_score():
    state = {"a": {"coverage": 90, "tests": 2, "failed": [], "loc": 10, "depends": []},
             "b": {"coverage": 40, "tests": 1, "failed": [], "loc": 10, "depends": ["a"]}}
    mutants = [{"id": f"m{n}", "file": "models/a.py", "line": n, "function": "A.f", "op": "comparison", "original": "x > 1",
                "mutated": "x <= 1", "status": s, "killers": []}
               for n, s in enumerate(("killed", "killed", "killed", "survived", "not reached", "not reached"))]
    graphs = {"custom": "<svg></svg>"}
    meta = {"generated_at": "2026-01-01T10:00:00", "mutation": {"a": {"addon": "a", "mutants": mutants}}}
    page = report_html.render(state, report.summarize(state), None, None, None, [], [], graphs, meta)
    data = json.loads(page.split('<script type="application/json" id="data">')[1].split("</script>")[0])
    a, b = data["addons"]["a"], data["addons"]["b"]
    assert a["color"] == report_html.coverage_color(90) and a["mutation"] == report_html.coverage_color(50)  # 3 of 6
    assert b["mutation"] is None  # not run by jsa mutation: no color
    assert "mutation score 50% of all the changes (75% of those reached)" in a["tip"]
    assert '<select id="colorby">' in page and 'data-name="Mutation score (of all the changes)"' in page
    without = report_html.render(state, report.summarize(state), None, None, None, [], [], graphs, {"generated_at": "2026-01-01T10:00:00"})
    assert 'id="colorby"' not in without and '<span id="colorname">Coverage</span>' in without  # coverage only
    # the user's case (2026-12-25): measured by jsa structure --mutation, never by -c: a mutation color, no coverage one
    # (the page's dashed border follows the color chosen); run but no score: the tooltip says why
    state = {"c": {"coverage": None, "loc": 10, "depends": []}, "d": {**state["a"]}, "e": {**state["a"]}}
    meta = {"generated_at": "2026-01-01T10:00:00", "mutation": {"c": {"mutants": mutants}, "d": {"mutants": []}},
            "mutation_outdated": {"e": {"mutants": mutants}}}
    data = json.loads(report_html.render(state, report.summarize(state), None, None, None, [], [], graphs, meta)
                      .split('<script type="application/json" id="data">')[1].split("</script>")[0])["addons"]
    assert data["c"]["color"] is None and data["c"]["mutation"] == report_html.coverage_color(50)
    assert data["d"]["mutation"] is None and "jsa mutation: nothing to change in its code" in data["d"]["tip"]
    assert data["e"]["mutation"] is None and "jsa mutation: out of date (its code changed since)" in data["e"]["tip"]
    # measured before a change in an addon it depends on: colored, marked for the measure concerned only
    state, meta["mutation"] = {"c": {**state["d"], "older": {"own": "x"}}, "d": {**state["d"]}}, {
        "c": {"mutants": mutants}, "d": {"mutants": mutants, "older": True}}
    page = report_html.render(state, report.summarize(state), None, None, None, [], [], graphs, meta)
    data = json.loads(page.split('<script type="application/json" id="data">')[1].split("</script>")[0])["addons"]
    assert data["c"]["older"] == {"color": True, "mutation": False} and data["d"]["older"] == {"color": False, "mutation": True}
    assert "≈ 90% coverage" in data["c"]["tip"] and "≈ mutation score 50%" in data["d"]["tip"] and data["c"]["color"]
    assert '<i class="dot old">≈</i>' in page and '<i class="dot old">' not in without


def test_without_a_profile_the_one_running_the_odoo_version_of_the_addons(tmp_path, monkeypatch, capsys):
    for name, version in (("a", "19.0.1.0.0"), ("b", "19.0.2.0.0"), ("c", "17.0.1.0.0")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__manifest__.py").write_text(f"{{'name': '{name}', 'version': '{version}'}}")
    versions = {"old": 17, "new": 19, "new_too": 19}
    monkeypatch.setattr(config, "load_profile", lambda name, conf: {"name": name})
    monkeypatch.setattr(odoo, "major_version", lambda profile: versions[profile["name"]])
    conf = {"profiles": {"old": {}, "new": {}}}
    assert codebase.profile_of_addons(conf, [tmp_path]) == "new"  # 19: the most common version of the manifests
    assert "🔧 Profile 'new': it runs Odoo 19, the version of your addons (-p to choose another)" in capsys.readouterr().out
    for profiles, why in (({"old": {}}, "no profile of config.toml runs Odoo 19, the version of your addons"),
                          ({"new": {}, "new_too": {}}, "several profiles (new, new_too) run Odoo 19")):
        with pytest.raises(typer.Exit):
            codebase.profile_of_addons({"profiles": profiles}, [tmp_path])
        assert f"❌ Which profile? {why}" in capsys.readouterr().out
    # the command: -p always wins; without it, the profile of the addons' version
    chosen = []
    monkeypatch.setattr(config, "load_config", lambda: conf)
    monkeypatch.setattr(config, "addons_roots", lambda conf: [tmp_path])
    monkeypatch.setattr(codebase, "coverage_profile_of", lambda name, conf: chosen.append(name) or {})
    monkeypatch.setattr(codebase, "analyse", lambda *args, **kwargs: None)
    for profile in (None, "old"):
        codebase.structure(coverage_enabled=True, profile=profile, standard_tests=False, force=False, changed=False,
                           with_mutation=False, database_name=None, with_code=False, open_it=False)
    assert chosen == ["new", "old"]
    with pytest.raises(typer.Exit):  # --force alone: it would do nothing
        codebase.structure(coverage_enabled=False, profile=None, standard_tests=False, force=True, changed=False,
                           with_mutation=False, database_name=None, with_code=False, open_it=False)
    assert "❌ --force needs -c or --mutation" in capsys.readouterr().out


def test_only_jsa_structure_prints_the_overview(tmp_path, monkeypatch, capsys):
    # the user's rule (2026-12-25): the terminal says what the command did and what needs action now, the facts are in
    # the report. jsa mutation and jsa backfill make the report without its totals; the enterprise dependencies of
    # the addons are printed by no command (one line per addon: most of them at work)
    for name, depends in (("a", ["base", "ent_mod"]), ("b", ["a"])):
        (tmp_path / "roots" / name).mkdir(parents=True)
        (tmp_path / "roots" / name / "__manifest__.py").write_text(f"{{'name': '{name}', 'depends': {depends}}}")
    monkeypatch.setattr(config, "REVIEWED_FILE", tmp_path / "reviewed.toml")
    monkeypatch.setattr(codebase, "enterprise_modules", lambda conf: {"ent_mod"})
    out = tmp_path / "out"
    out.mkdir()
    said = lambda: [line for line in capsys.readouterr().out.splitlines() if "graphviz" not in line]  # not installed
    codebase.analyse({}, [tmp_path / "roots"], out)  # jsa structure
    lines = said()
    assert lines[0] == "🧭 Drawing the dependency graph..." and lines[1].startswith("📦 2 addons, ")
    assert "🔒 Security review: nothing to review" in lines and f"✅ Report: {out / report.REPORT_FILE}" in lines
    assert not [line for line in lines if "enterprise" in line]
    codebase.analyse({}, [tmp_path / "roots"], out, overview=False)  # jsa mutation, jsa backfill: their own lines
    assert said() == []
    state, _ = report.load_state(out)
    assert state["a"]["enterprise"] == ["ent_mod"]  # in the report
    assert report.totals({**report.summarize(state), "date": "x"}) == ("2 addons, 2 lines, coverage not measured, "
                                                                       "0/0 tests passed, 0 not installable")
