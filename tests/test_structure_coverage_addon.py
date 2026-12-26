"""jsa coverage <addon>: the table, the database it runs in; what Odoo sees while installing dependencies."""
from pathlib import Path

import pytest
import typer

from jsa.core import odoo_db
from jsa.core.addons import only_addons
from jsa.structure import coverage, coverage_addon


def region(executed, missing, branches=(), start=1):
    return {"executed_lines": executed, "missing_lines": missing, "missing_branches": [list(b) for b in branches],
            "start_line": start, "summary": {"covered_lines": len(executed), "num_statements": len(executed) + len(missing),
                                             "covered_branches": 0, "num_branches": len(branches)}}


def test_what_is_not_covered_is_written_like_coverage_report():
    data = {"executed_lines": [5, 6, 9, 12], "missing_lines": [1, 4, 7, 10, 14, 15, 18],
            "functions": {"": region([], [1, 4, 14]),  # run when Odoo imports the module: not counted
                          # 7 and 10 are not together: 9 ran between them. 6->7 is said by line 7
                          "A.f": region([5, 6, 9, 12], [7, 10], [(6, 7), (9, 12), (12, -5)]),
                          # 16 and 17 are a comment: 15 and 18 go together; a branch of a line not run says nothing
                          "A.g": region([], [15, 18], [(15, 18)])}}
    assert coverage_addon.not_covered(data) == "7, 9->12, 10, 12->exit, 15-18"


def test_the_table_has_one_line_per_file_with_code_in_functions(tmp_path):
    addon = tmp_path / "acme"
    fields_only = {"executed_lines": [1], "missing_lines": [], "functions": {"": region([1], [])}}
    data = {"files": {str(addon / "models" / "b.py"): {"executed_lines": [2, 3], "missing_lines": [4],
                                                       "functions": {"B.f": region([2, 3], [4])}},
                      str(addon / "a.py"): {"executed_lines": [2], "missing_lines": [], "functions": {"f": region([2], [])}},
                      str(addon / "models" / "fields.py"): fields_only}}
    assert coverage_addon.table(data, addon) == [("a.py", "100%", ""), ("models/b.py", "67%", "4")]


class Runner:
    profile, demo_args = {}, ["--with-demo"]
    ran = None

    def run(self, db, install, label, **options):
        self.ran = (db, install, options["update"], self.demo_args)
        return coverage.LogInfo()


@pytest.mark.parametrize("installed", [True, False])
def test_the_addon_is_updated_in_the_database_or_installed(installed, monkeypatch):
    monkeypatch.setattr(coverage_addon.odoo_db, "database_version", lambda db: 19)
    monkeypatch.setattr(coverage_addon.odoo, "major_version", lambda profile: 19)
    monkeypatch.setattr(coverage_addon.odoo, "installed_modules", lambda db, names: set(names) if installed else set())
    monkeypatch.setattr(coverage, "results_of", lambda runner, db, info, addons: {"acme": "measured"})
    runner = Runner()
    assert coverage_addon.run_in("work", "acme", Path("acme"), "19", runner) == "measured"
    assert runner.ran == ("work", ["acme"], installed, [])  # no demo data added to the user's database


def test_a_database_of_another_odoo_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(odoo_db.pg, "psql", lambda db, sql: "17.0.1.3\n")
    monkeypatch.setattr(coverage_addon.odoo, "major_version", lambda profile: 19)
    runner = Runner()
    with pytest.raises(typer.Exit):
        coverage_addon.run_in("old", "acme", Path("acme"), "19", runner)
    assert runner.ran is None and "'old' is an Odoo 17 database" in capsys.readouterr().out


def test_installing_dependencies_odoo_sees_no_other_custom_addon(tmp_path):
    custom, standard = tmp_path / "custom", tmp_path / "odoo" / "addons"
    for addon in (custom / "c_base", custom / "c_glue", standard / "mail"):
        addon.mkdir(parents=True)
        (addon / "__manifest__.py").write_text("{}")
    profile = {"addons_paths": [str(custom), str(standard)], "odoo_root": str(tmp_path / "odoo")}
    # c_glue (auto_install) would be installed with mail, then not tested on Odoo 19
    assert only_addons(profile, {"c_base", "c_glue"}, ["mail"], tmp_path / "a")["addons_paths"] == [str(standard)]
    try:
        paths = only_addons(profile, {"c_base", "c_glue"}, ["mail", "c_base"], tmp_path / "b")["addons_paths"]
    except OSError:
        pytest.skip("links need a right on Windows")
    assert paths == [str(tmp_path / "b"), str(standard)] and [p.name for p in (tmp_path / "b").iterdir()] == ["c_base"]
