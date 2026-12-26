"""'jsa coverage <module> -d <db>': the coverage of one addon in the terminal, while you write its tests.

Like 'coverage run odoo-bin -u <module> --test-enable' then 'coverage report --show-missing', counted like the report of
'jsa structure -c': only the code inside functions, run by the tests of the addon (see coverage.module_coverage)."""
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Optional

import typer

from ..core import config, odoo, odoo_db, pg, ui
from ..core.addons import DependencyGraph, find_addons, read_manifests, standard_depends
from . import codebase, coverage

LOG_FILE = "coverage_addon_odoo.log"


def not_covered(data: dict) -> str:
    """What a file of 'coverage json' has not covered in its functions, written like 'coverage report --show-missing':
    '45-47, 52, 60->63, 70->exit'. The lines not run that follow each other are together, whatever is between them (a
    comment); a branch is given only when both its ends ran, else its lines say it."""
    inside = [region for function, region in data["functions"].items() if function]
    missing = {line for region in inside for line in region["missing_lines"]}
    found, block = [], []
    for line in sorted({*data["executed_lines"], *data["missing_lines"]}) + [None]:
        if line in missing:
            block.append(line)
        elif block:
            found.append((block[0], str(block[0]) if len(block) == 1 else f"{block[0]}-{block[-1]}"))
            block = []
    found += [(line, f"{line}->{target if target > 0 else 'exit'}") for region in inside
              for line, target in region.get("missing_branches", []) if line not in missing and target not in missing]
    return ", ".join(text for _, text in sorted(found))


def table(coverage_json: dict, addon: Path) -> list[tuple[str, str, str]]:
    """(file, its coverage, what is not covered) of each file of the addon having code in functions."""
    lines = []
    for path, data in sorted(coverage_json.get("files", {}).items()):
        file = coverage.module_coverage({"files": {path: data}}, {"it": addon})["it"]
        if file['statements']:
            lines.append((Path(path).resolve().relative_to(addon.resolve()).as_posix(), f"{file['coverage']}%",
                          not_covered(data)))
    return lines


def run_in(db: str, name: str, path: Path, profile_name: str, runner: coverage.OdooRunner) -> coverage.Result:
    """The tests of an addon run in a database of the user, where it is updated (or installed)."""
    version, wanted = odoo_db.database_version(db), odoo.major_version(runner.profile)
    if version != wanted:  # updating it with another Odoo would break it
        typer.echo(f"❌ '{db}' is an Odoo {version or '?'} database and the profile '{profile_name}' runs Odoo {wanted}: "
                   "nothing done")
        raise typer.Exit(code=1)
    installed = bool(odoo.installed_modules(db, [name]))
    typer.echo(f"🧪 {'Updating' if installed else 'Installing'} {name} in '{db}' and running its tests...")
    runner.demo_args = []  # the database stays with or without demo data
    info = runner.run(db, [name], name, test=[name], sources=[path], update=installed)
    if info.failed:
        return coverage.not_installed(info, runner.custom)
    return coverage.results_of(runner, db, info, {name: path})[name]


def coverage_command(
    module: str = typer.Argument(..., help="The addon to test"),
    database: Optional[str] = typer.Option(None, "--database", "-d", help="Run the tests in this database (seconds): the "
                                           "addon is updated there, or installed. Without it: in a temporary one, with "
                                           "only the dependencies of the addon (minutes)"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="Profile key from config.toml \\[profiles] "
                                          "(by default: the only one running the Odoo version of your addons)"),
    data_dir: Path = typer.Option(config.DEFAULT_DATA_DIR, "--data-dir", help="Odoo data_dir, where the filestore of the "
                                  "database is"),
):
    """Run the tests of one addon and show its coverage: per file, the percentage and what is not covered, then the total.

    Counted like jsa structure -c: only the code inside functions, run by the tests. The report is not changed.
    """
    started = time.monotonic()
    conf = config.load_config()
    time_limit = codebase.test_timeout(conf, warn=True)
    roots = config.addons_roots(conf)
    found = find_addons(roots)
    manifests = read_manifests(found, warn=False)
    addons = {a.name: a for a in found if a.name in manifests}
    if module not in addons:
        typer.echo(f"❌ {module}: no such addon in [codebase] addons_roots ({config.settings_file()})")
        raise typer.Exit(code=1)
    if database and not pg.exists(database):
        typer.echo(f"❌ No database '{database}' (jsa list shows them)")
        raise typer.Exit(code=1)
    name = profile or codebase.profile_of_addons(conf, roots)
    odoo_profile = codebase.coverage_profile_of(name, conf)
    log_file = config.ANALYSIS_DIR / LOG_FILE
    with tempfile.TemporaryDirectory(prefix="jsa_coverage_") as tmp:
        runner = coverage.OdooRunner(odoo_profile, Path(tmp), log_file, time_limit=time_limit, custom=addons,
                                     data_dir=data_dir.expanduser() if database else None)
        try:
            if database:
                result = run_in(database, module, addons[module], name, runner)
            else:
                graph = DependencyGraph({**standard_depends(odoo_profile),
                                         **{n: m.get('depends', []) for n, m in manifests.items()}}, custom=addons)
                result = coverage.run_isolated({module: addons[module]}, graph, runner)[module]
        finally:
            runner.drop_all()  # the temporary ones only
    if result.coverage == coverage.NOT_INSTALLABLE:
        typer.echo(f"❌ {module}: {result.note}")
        if result.error:
            typer.echo(textwrap.indent(result.error, "   "))
        typer.echo(f"   Odoo log: {log_file}")
        raise typer.Exit(code=1)
    lines = table(runner.measured, addons[module])
    if lines:
        lines = [("File", "Cover", "Not covered"), *lines, ("TOTAL", f"{result.coverage}%", "")]
        width = max(len(file) for file, _, _ in lines)
        typer.echo("")
        for file, percent, missing in lines:
            typer.echo(f"{file:<{width}}  {percent:>5}  {missing}".rstrip())
        typer.echo("")
    else:
        typer.echo(f"ℹ️ {module}: nothing to cover (only the code inside functions counts)")
    took = ui.duration(time.monotonic() - started)
    for line in odoo.skipped_lines(result.skipped):
        typer.echo(line)
    if result.failed:
        typer.echo(f"❌ {result.failures} of {ui.plural(result.tests, 'test')} failed ({took}): {', '.join(result.failed)}")
        for test, why in result.reasons.items():
            typer.echo(f"\n   {test}\n{textwrap.indent(why, '      ')}")
        if result.reasons:
            typer.echo("")
        typer.echo(f"   Odoo log: {log_file}")
        raise typer.Exit(code=1)
    typer.echo(f"✅ {ui.plural(result.tests, 'test')} passed ({took})" if result.tests else f"⚠️ No test ran ({took})")


def register(app: typer.Typer):
    app.command("coverage")(coverage_command)
