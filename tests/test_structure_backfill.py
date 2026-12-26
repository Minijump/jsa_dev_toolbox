"""jsa backfill (jsa/structure/backfill.py): what can be checked without Odoo. The real run: ~/jsa_testenv/backfill_check.sh."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from jsa.core import config
from jsa.structure import backfill, codebase, mutants, report, report_html

ROOT = Path(__file__).resolve().parent.parent


def test_the_sample_is_a_valid_plan():
    plan = backfill.read_plan(ROOT / "backfill.toml.sample")
    assert [c["commit"] for c in plan["commits"]] == ["4f2a9c1", "v2.0"]
    assert plan["commits"][1]["event"] == "Release 2.0" and plan["events"][0]["date"] == "2025-09-01"
    assert plan["profiles"] == {} and "modes" not in plan


def test_mistakes_in_the_plan_are_refused(tmp_path, capsys, monkeypatch):
    plan = tmp_path / "backfill.toml"
    for text, why in (("", "no [[commits]] to record"),
                      ("[[commits]]\ncomit = 'abc'\n", "has the key(s) comit, which do not exist"),
                      ("[[commits]]\nevent = 'x'\n", "needs commit = "),
                      ("[[commits]]\ncommit = 'a'\n[[events]]\ndate = 'soon'\nevent = 'x'\n", "[[events]] #1 needs date"),
                      ("[[commits]]\ncommit = 'a'\n[profiles]\nseventeen = '17'\n", "[profiles] gives a profile"),
                      ("[[commit]]\ncommit = 'a'\n", "commit do(es) not exist"),
                      ("[[commits]]\ncommit = 'a'\nevent = ''\n", "event must be a text"),
                      # before 0.37: each commit is now measured per module and whole
                      ("modes = ['whole']\n[[commits]]\ncommit = 'a'\n", "modes no longer exists (jsa 0.37)")):
        plan.write_text(text)
        with pytest.raises(typer.Exit):
            backfill.read_plan(plan)
        assert why in capsys.readouterr().out
    with pytest.raises(typer.Exit):
        backfill.read_plan(tmp_path / "missing.toml")
    out = capsys.readouterr().out
    assert "missing.toml: copy " in out and "backfill.toml.sample there" in out
    # at the root of the toolbox; in a project, in its .jsa/ folder
    monkeypatch.setattr(config, "TOOLBOX_DIR", tmp_path / "toolbox")
    monkeypatch.setattr(config, "PROJECT_DIR", None)
    assert backfill.plan_file() == tmp_path / "toolbox" / "backfill.toml"
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    assert backfill.plan_file() == tmp_path / ".jsa" / "backfill.toml"
    # where the plugin of jsa 0.39 read it: said where it goes now
    monkeypatch.setattr(config, "PROJECT_DIR", None)
    (tmp_path / "toolbox" / "plugins" / "backfill").mkdir(parents=True)
    (tmp_path / "toolbox" / "plugins" / "backfill" / "backfill.toml").write_text("[[commits]]\ncommit = 'a'\n")
    with pytest.raises(typer.Exit):
        backfill.read_plan()
    assert "backfill is part of jsa since 0.40: move" in capsys.readouterr().out
    plan.write_text("[[commits]]\ncommit = 'a'\n[profiles]\n17 = 'odoo17'\n")
    assert backfill.read_plan(plan)["profiles"] == {"17": "odoo17"}


def test_the_odoo_version_of_the_code_and_its_profile(monkeypatch):
    manifests = {"a": {"version": "17.0.1.0.0"}, "b": {"version": "17.0.2.1.0"}, "c": {"version": "19.0.1.0.0"},
                 "d": {"version": "1.0"}, "e": {}}
    assert backfill.odoo.written_for(manifests) == 17  # the most common
    assert backfill.odoo.written_for({"x": {"version": "1.2"}}) is None
    conf = {"profiles": {"old": {}, "new": {}, "new_too": {}}}
    versions = {"old": 17, "new": 19, "new_too": 19}
    monkeypatch.setattr(backfill.config, "load_profile", lambda name, conf: {"name": name})
    monkeypatch.setattr(backfill.odoo, "major_version", lambda profile: versions[profile["name"]])
    assert backfill.profile_for(17, {}, conf) == "old"  # the only profile running Odoo 17
    with pytest.raises(ValueError, match=r"several profiles \(new, new_too\) of config.toml run Odoo 19"):
        backfill.profile_for(19, {}, conf)
    assert backfill.profile_for(19, {"19": "new_too"}, conf) == "new_too"  # said in backfill.toml
    with pytest.raises(ValueError, match="no profile of config.toml run Odoo 16"):
        backfill.profile_for(16, {}, conf)
    with pytest.raises(ValueError, match="no profile 'typo' in config.toml"):
        backfill.profile_for(19, {"19": "typo"}, conf)
    with pytest.raises(ValueError, match="no manifest says"):
        backfill.profile_for(None, {}, conf)


def test_the_recorded_commits(tmp_path):
    report.save_run(tmp_path, {"commit": "b" * 40, "code_date": "2025-09-01T10:00:00", "coverage": 50.0})
    report.save_run(tmp_path, {"commit": "a" * 40, "code_date": "2025-06-01T10:00:00", "coverage": 40.0,
                               "measures": {"TODO": 3}, "security": {"eval": ["x"]}})
    (report.runs_folder(tmp_path) / "broken.json").write_text("not json")
    runs = report.load_runs(tmp_path)
    assert [r["commit"][0] for r in runs] == ["a", "b"]  # in the order of their code, whatever the file names
    assert (report.runs_folder(tmp_path) / f"{'a' * 12}.json").exists()
    # measured again: replaced, never twice
    report.save_run(tmp_path, {**runs[1], "coverage": 52.0})
    assert [r["coverage"] for r in report.load_runs(tmp_path)] == [40.0, 52.0]
    assert backfill.missing_measures(runs, ["TODO", "sudo"]) == {"a" * 40: ["sudo"], "b" * 40: ["TODO", "sudo"]}
    assert backfill.missing_security(runs) == {"b" * 40}  # recorded before jsa had the review
    assert backfill.with_event(runs[0], "Release 2.0")["event"] == "Release 2.0"
    assert "event" not in backfill.with_event({**runs[0], "event": "old"}, None)  # the event follows backfill.toml
    report.forget_run(tmp_path, "a" * 40)
    assert [r["commit"][0] for r in report.load_runs(tmp_path)] == ["b"]
    plan = tmp_path / "backfill.toml"
    plan.write_text('[[commits]]\ncommit = "x"\n[[events]]\ndate = "2025-07-01"\nevent = "Hired"\n'
                    '[[events]]\ndate = "soon"\nevent = "broken"\n')
    assert report.plan_events(plan) == [{"date": "2025-07-01", "event": "Hired"}]
    assert report.plan_events(tmp_path / "missing.toml") == []


def test_the_branch_of_the_code(tmp_path):
    repo = tmp_path / "repo"
    (repo / "addons" / "a").mkdir(parents=True)
    git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                                       capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q", "-b", "main")
    (repo / "addons" / "a" / "__manifest__.py").write_text("{}")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    first = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "feature")
    (repo / "addons" / "a" / "x.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-q", "-m", "two")
    branch = codebase.branch_of([repo / "addons"])
    assert branch["branch"] == "feature" and branch["commit"] == git("rev-parse", "HEAD") and not branch["dirty"]
    assert branch["commits"] == {first, branch["commit"]}
    git("checkout", "-q", "main")
    assert codebase.branch_of([repo / "addons"])["commits"] == {first}  # the commit of the feature is not in main
    (repo / "addons" / "a" / "__manifest__.py").write_text("{'x': 1}")
    assert codebase.branch_of([repo / "addons"])["dirty"]
    assert codebase.branch_of([tmp_path / "elsewhere"]) is None  # not in git


def test_the_worktree_moves_through_the_commits_and_leaves_the_checkout_alone(tmp_path):
    repo = tmp_path / "repo"
    (repo / "addons" / "a").mkdir(parents=True)
    git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                                       capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q")
    (repo / "addons" / "a" / "__manifest__.py").write_text("{'version': '17.0.1.0.0'}")
    git("add", ".")
    git("commit", "-q", "-m", "17")
    old = git("rev-parse", "HEAD")
    (repo / "addons" / "a" / "__manifest__.py").write_text("{'version': '19.0.1.0.0'}")
    git("commit", "-q", "-am", "19")
    new = git("rev-parse", "HEAD")  # names are resolved in the repository: in the worktree, HEAD is its own
    (repo / "mine.txt").write_text("work in progress")  # the user's checkout: never touched
    assert backfill.repository([repo / "addons"]) == repo.resolve()
    assert backfill.resolve(repo, "HEAD~1") == old
    with pytest.raises(typer.Exit):
        backfill.resolve(repo, "no_such_commit")
    with backfill.worktree(repo) as tree:
        backfill.checkout(tree, old)
        assert "17.0" in (tree / "addons" / "a" / "__manifest__.py").read_text()
        (tree / "addons" / "a" / "__pycache__").mkdir()  # left by Odoo: removed before the next commit
        backfill.checkout(tree, new)
        assert "19.0" in (tree / "addons" / "a" / "__manifest__.py").read_text()
        assert not (tree / "addons" / "a" / "__pycache__").exists()
    assert not tree.exists() and len(git("worktree", "list").splitlines()) == 1
    assert (repo / "mine.txt").read_text() == "work in progress" and "19.0" in (repo / "addons" / "a" / "__manifest__.py").read_text()
    assert backfill.commit_date(repo, old)[:4].isdigit()


def _step(name: str, date: str, **keys) -> backfill.Step:
    return backfill.Step(name, name * 40, date, 19, "19", len(keys), keys=keys)


def _measured(monkeypatch, tmp_path, verdicts: dict) -> list[str]:
    """The backfill without git nor Odoo: `verdicts` {addon: the statuses of its changes, None: not measured, an
    exception: raised}. Returns what is measured, filled as it goes: 'commit addon'."""
    done, at = [], {}
    monkeypatch.setattr(backfill, "checkout", lambda tree, sha: at.update(sha=sha))
    monkeypatch.setattr(backfill, "in_worktree", lambda profile, repo, tree: profile)
    monkeypatch.setattr(backfill.config, "load_profile", lambda name, conf: {})
    monkeypatch.setattr(backfill.config, "ANALYSIS_DIR", tmp_path)
    monkeypatch.setattr(backfill.mutation, "Addons", lambda *args, **kw: SimpleNamespace(paths={}, graph=None, skip=[]))

    def measure(name, *args):
        done.append(f"{at['sha'][0]} {name}")
        found = verdicts[name]
        if isinstance(found, BaseException):
            raise found
        return found and {"mutants": [{"status": status} for status in found]}
    monkeypatch.setattr(backfill.mutation, "measure", measure)
    return done


def _add(tmp_path, steps) -> list[str]:
    return backfill.add_mutation({}, steps, tmp_path, tmp_path, tmp_path, [], 10, None)


def test_mutation_of_the_commits_each_version_of_an_addon_once(tmp_path, monkeypatch, capsys):
    for commit in "abc":
        report.save_run(tmp_path, {"commit": commit * 40, "code_date": f"2025-0{ord(commit) - 96}-01T10:00:00", "coverage": 50.0})
    # known by jsa mutation on today's code: not measured again
    (tmp_path / "mutation").mkdir()
    (tmp_path / "mutation" / "stock.json").write_text(json.dumps({
        "addon": "stock", "fingerprint": "k9" + "0" * 62, "mutants": [{"status": "killed"}, {"status": "not reached"}]}))
    steps = [_step("a", "2025-01-01", sale="k1", base="k2"), _step("b", "2025-02-01", sale="k1", base="k3"),
             _step("c", "2025-03-01", sale="k4", stock="k9" + "0" * 14), _step("d", "2025-04-01", sale="k5")]  # d: not recorded
    done = _measured(monkeypatch, tmp_path, {"sale": ["killed", "killed", "survived", "not reached"], "base": None})
    assert _add(tmp_path, steps) == ["a: base", "b: base"]
    assert done == ["a sale", "a base", "b base", "c sale"]
    runs = report.load_runs(tmp_path)
    assert all(run["mutation"]["done"] and run["coverage"] == 50.0 for run in runs)
    assert runs[1]["mutation"]["addons"]["sale"] == {"key": "k1", "killed": 2, "survived": 1, "not reached": 1}
    assert [report_html.run_mutation(run) for run in runs] == [(50.0, 66.7), (50.0, 66.7), (50.0, 75.0)]  # c: 3 of 6, 3 of 4
    assert "1 addon to measure, 1 with the same code as one already measured" in capsys.readouterr().out
    assert _add(tmp_path, steps) == ["a: base", "b: base"] and done[4:] == ["a base", "b base"]  # only what could not be
    done = _measured(monkeypatch, tmp_path, {"base": ["killed"]})
    assert _add(tmp_path, steps) == [] and _add(tmp_path, steps) == [] and done == ["a base", "b base"]  # then nothing
    assert [report_html.run_mutation(run) for run in report.load_runs(tmp_path)][:2] == [(60.0, 75.0), (60.0, 75.0)]
    steps[0].keys["new"] = "k7"  # an addon added to [mutation] addons since
    _measured(monkeypatch, tmp_path, {"new": ["killed"]})
    _add(tmp_path, steps)
    assert report_html.run_mutation(report.load_runs(tmp_path)[0]) == (66.7, 80.0)


def test_mutation_of_the_commits_stopped_then_continued(tmp_path, monkeypatch):
    report.save_run(tmp_path, {"commit": "a" * 40, "code_date": "2025-01-01T10:00:00"})
    steps = [_step("a", "2025-01-01", base="k1", sale="k2")]
    _measured(monkeypatch, tmp_path, {"base": ["killed"], "sale": KeyboardInterrupt()})
    with pytest.raises(KeyboardInterrupt):
        _add(tmp_path, steps)
    run, = report.load_runs(tmp_path)
    assert list(run["mutation"]["addons"]) == ["base"] and report_html.run_mutation(run) is None  # not all of it: not drawn
    done = _measured(monkeypatch, tmp_path, {"sale": ["survived"]})
    _add(tmp_path, steps)
    assert done == ["a sale"] and report_html.run_mutation(report.load_runs(tmp_path)[0]) == (50.0, 50.0)


def test_mutation_made_with_other_rules_is_not_compared():
    run = {"mutation": {"rules": -1, "done": True, "addons": {"sale": {"key": "k", "killed": 1, "survived": 0, "not reached": 0}}}}
    assert report_html.run_mutation(run) is None and backfill.missing_mutation(run, ["sale"]) == ["sale"]
    assert backfill.missing_mutation({}, ["sale"]) == ["sale"]


def test_the_chart_of_the_mutation_score():
    def run(month, killed=None):
        measured = {"mutation": {"rules": mutants.RULES_VERSION, "done": True, "addons": {
            "sale": {"key": "k", "killed": killed, "survived": 10, "not reached": 30}, "x": {"key": "y", "failed": True}}}}
        return {"commit": f"{month}" * 40, "code_date": f"2025-0{month}-01T10:00:00", "coverage": 50.0, "loc": 100,
                **(measured if killed is not None else {})}
    page = report_html._trend([run(1), run(2), run(3)])
    assert 'data-chart="mutation"' not in page and "mutation score" not in page  # never asked for: nothing about it
    page = report_html._trend([run(1, 40), run(2), run(3, 60)])
    assert page.index('data-chart="coverage"') < page.index('data-chart="mutation" open>') < page.index('data-chart="loc"')
    chart = page[page.index('data-chart="mutation"'):page.index('data-chart="loc"')]
    assert '<span class="tnow">60%</span><span class="tnote">of those the tests reach 85.7%</span>' in chart
    assert "of all the changes</span>" in chart and "1 addon, 100 changes (1 addon not measured)" in chart
