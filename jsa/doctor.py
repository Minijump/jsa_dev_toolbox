"""jsa doctor: check that everything jsa relies on is installed and configured."""
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Iterator, Optional

import typer

from . import self_update
from .core import config, odoo, pg, plugins, ui
from .core.addons import find_addons
from .db import databases, restore, restore_sql, restore_steps
from .structure import coverage

OK, WARN, FAIL = "✅", "⚠️", "❌"
Check = tuple[str, str, str]  # level, icon, message


def _run(*cmd: str) -> tuple[bool, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return res.returncode == 0, (res.stdout or res.stderr).strip()


def _sql(query: str) -> tuple[bool, str]:
    return _run("psql", "-X", "-q", "-tA", "-d", "postgres", "-c", query)


def _size(paths=(), names=()) -> Optional[int]:
    """The bytes taken on the disk by files and folders, and by databases; None when they could not be read."""
    total = 0
    if paths:
        _, out = _run("du", "-sc", "--block-size=1", *map(str, paths))  # its last line is the total, even after an error
        last = out.splitlines()[-1].split()[0] if out else ""
        if not last.isdigit():
            return None
        total += int(last)
    if names:
        listed = ", ".join("'" + name.replace("'", "''") + "'" for name in names)
        ok, out = _sql(f"SELECT sum(pg_database_size(datname)) FROM pg_database WHERE datname IN ({listed});")
        if not (ok and out.isdigit()):
            return None
        total += int(out)
    return total


def _shown(size: Optional[int]) -> str:
    return "size unknown" if size is None else restore_sql.human_size(size)


def _first(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def check_postgres(data_dir: Path) -> Iterator[Check]:
    missing = [tool for tool in ("psql", "createdb", "dropdb") if not shutil.which(tool)]
    if missing:
        yield FAIL, "🐘", f"PostgreSQL tools not found: {', '.join(missing)} (sudo apt install postgresql-client)"
        return
    ok, out = _sql("SELECT current_user || '|' || rolsuper || '|' || current_setting('server_version') FROM pg_roles WHERE rolname = current_user;")
    if not ok:
        yield FAIL, "🐘", f"Cannot connect to PostgreSQL: {out.splitlines()[-1] if out else 'no answer'}"
        return
    user, superuser, version = out.split('|')
    yield OK, "🐘", f"PostgreSQL {version} reachable as '{user}'"
    if superuser == 't':
        yield OK, "👑", "Your role is superuser: restore never needs sudo"
    else:
        yield OK, "🙋", "Your role is not superuser: restore asks for sudo only when a dump uses pgvector"
    ok, out = _sql("SELECT default_version FROM pg_available_extensions WHERE name = 'vector';")
    if ok and out:
        yield OK, "🧬", f"pgvector {out} available"
    else:
        yield WARN, "🧬", "pgvector not installed: dumps of databases using it (Odoo AI) will not restore (sudo apt install postgresql-<version>-pgvector)"
    filestore = pg.filestores(data_dir)
    ok, out = _sql("SELECT datname FROM pg_database;")
    if ok and filestore.is_dir():
        orphans = sorted(d.name for d in filestore.iterdir() if d.is_dir() and d.name not in out.split())
        if orphans:
            size = _shown(_size([filestore / name for name in orphans]))
            yield WARN, "👻", f"{len(orphans)} filestore(s) without database, {size}, in {filestore}: {_first(orphans)} (can be deleted)"
        else:
            yield OK, "🗂️", f"No filestore without database in {filestore}"


def check_tools() -> Iterator[Check]:
    for tool, icon, why in (("git", "🐙", "needed by jsa update and jsa version"),
                            ("pipx", "📦", "needed by jsa update"),
                            ("dot", "🕸️", "needed to draw the dependency graph (sudo apt install graphviz)")):
        if shutil.which(tool):
            yield OK, icon, f"{tool} found"
        else:
            yield WARN, icon, f"{tool} not found: {why}"
    browser = odoo.browser()
    if browser:
        yield OK, "🌐", f"{Path(browser).name} found: Odoo can run the tours"
    else:
        yield WARN, "🌐", ("Chrome not found: Odoo skips the tours, their code counts as not tested (install Google Chrome "
                          "or Chromium here, in WSL, or set ODOO_BROWSER_BIN)")
    try:
        matches = self_update.installed_matches_repo()
    except OSError:
        matches = True
    if matches:
        yield OK, "🏷️", f"jsa runs the code of {config.TOOLBOX_DIR}"
    else:
        yield WARN, "🏷️", "The installed jsa differs from the toolbox folder: run 'jsa update'"


LEFT = "left by a run that was stopped, or used by one running now. When none is running, delete with"


def temporary_folders(where: Path) -> list[Path]:
    """Those jsa makes while it works (tempfile: a prefix, 8 characters, open to the user only), here the ones of killed
    runs too. The command given deletes them: a folder that the user made themself must never be taken for one."""
    def made_by_jsa(path: Path) -> bool:
        try:
            info = path.lstat()
        except OSError:  # deleted since
            return False
        return stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid()
    name = re.compile(r"(jsa_((backfill|backfill_report|bisect|never_run|coverage|compare)_)?|odoo_restore_)[a-z0-9_]{8}")
    return sorted(p for p in where.iterdir() if name.fullmatch(p.name) and made_by_jsa(p))


def check_disk(data_dir: Path) -> Iterator[Check]:
    """What jsa keeps on the disk on purpose, then the temporary folders of killed runs."""
    kept = []
    zips = list(config.DUMPS_DIR.glob("*.zip"))
    if zips:
        kept.append(f"{ui.plural(len(zips), 'dump')} {_shown(sum(z.stat().st_size for z in zips))}")
    ok, out = _sql("SELECT datname FROM pg_database;")
    snapshots = sorted(n for n in out.splitlines() if n.endswith(databases.SNAPSHOT_SUFFIX)) if ok else []
    if snapshots:
        files = [folder for name in snapshots if (folder := pg.filestore(name, data_dir)).is_dir()]
        kept.append(f"{ui.plural(len(snapshots), 'snapshot')} {_shown(_size(files, snapshots))} ({_first(snapshots)})")
    reports = [folder for folder in {config.ANALYSIS_DIR, config.TOOLBOX_DIR / "codebase_analysis"} if folder.is_dir()]
    if reports:
        kept.append(f"reports and logs {_shown(_size(reports))}")
    if kept:
        yield OK, "💾", f"Kept on your disk by jsa: {', '.join(kept)}"
    left = temporary_folders(Path(tempfile.gettempdir())) if hasattr(os, "getuid") else []
    if left:
        yield WARN, "🧹", (f"{ui.plural(len(left), 'temporary folder')} of jsa, {_shown(_size(left))}, {LEFT}: "
                          f"rm -rf {' '.join(shlex.quote(str(p)) for p in left)}")


def temporary_databases(names: list[str], prefixes: set[str]) -> list[str]:
    """Those made by jsa while it measures (coverage and bisect: <db_prefix>_<6 hex>_<what>, mutation: <db_prefix>_mut_...,
    structure -d --compare: <db_prefix>_ref_<6 hex>)."""
    prefix = "|".join(map(re.escape, sorted(prefixes)))
    return sorted(n for n in names if re.fullmatch(rf"({prefix})((_mut)?_[0-9a-f]{{6}}_.+|_ref_[0-9a-f]{{6}})", n))


def check_leftovers(conf: dict) -> Iterator[Check]:
    """The databases a run of jsa drops at its end, still there: it was killed (its terminal closed)."""
    prefixes = {str(profile.get('db_prefix', 'cov')) for profile in conf.get('profiles', {}).values()} | {'cov'}
    ok, out = _sql("SELECT datname FROM pg_database;")
    left = temporary_databases(out.splitlines(), prefixes) if ok else []
    if left:
        yield WARN, "🧹", (f"{ui.plural(len(left), 'temporary database')} of jsa, {_shown(_size(names=left))}, {LEFT}: "
                          f"for db in {' '.join(left)}; do dropdb $db; done")


def check_config() -> Iterator[Check]:
    if config.PROJECT_DIR:
        yield OK, "📁", f"Project {config.PROJECT_DIR}: {config.settings_file()} on top of {config.CONFIG_FILE}"
    if not config.CONFIG_FILE.exists():
        yield WARN, "📄", f"No {config.CONFIG_FILE}: needed for the sanitize steps of restore, structure, pending-upgrades (copy config.example.toml)"
        if not config.PROJECT_DIR:
            return
    try:
        conf = config.load_config()
    except typer.Exit:
        yield FAIL, "📄", "config.toml is not valid (see the message above)"
        return
    yield OK, "📄", "config.toml is valid" + (" (the toolbox's and the project's)" if config.PROJECT_DIR else "")
    try:
        steps, _ = restore_steps.steps_from_config(conf)
    except typer.Exit:
        yield FAIL, "🧼", "The restore steps of config.toml are not valid (see the message above)"
    else:
        if steps:
            yield OK, "🧼", f"{len(steps)} sanitize step(s) run by restore (jsa's standard ones and yours)"
        else:
            yield WARN, "🧼", "Every restore step is switched off: restore leaves passwords, 2FA and expiration date unchanged"
    roots = config.addons_roots(conf)
    missing = [str(r) for r in roots if not r.is_dir()]
    if missing:
        yield FAIL, "📂", f"addons_roots not found: {', '.join(missing)}"
    elif roots:
        yield OK, "📂", f"{len(find_addons(roots))} custom addons in {len(roots)} addons_roots folder(s)"
    else:
        yield WARN, "📂", "No [codebase] addons_roots: structure and pending-upgrades have nothing to look at"
    for name in conf.get('profiles', {}):
        try:
            profile = config.load_profile(name, conf)
        except typer.Exit:
            yield FAIL, "🦉", f"Profile '{name}' is not usable (see the message above)"
            continue
        missing = [p for p in profile['addons_paths'] if not Path(p).is_dir()]
        if missing:
            yield FAIL, "🦉", f"Profile '{name}': addons_paths not found: {', '.join(missing)}"
            continue
        ok, out = _run(profile['python'], profile['odoo_bin'], "--version")
        if not ok:
            yield FAIL, "🦉", f"Profile '{name}': odoo-bin does not start: {out.splitlines()[-1] if out else '?'}"
            continue
        yield OK, "🦉", f"Profile '{name}': {out.splitlines()[-1]}"
        ok, out = _run(profile['python'], "-c", "import coverage; print(coverage.__version__)")
        if ok and coverage.too_old(out):
            yield WARN, "🎯", (f"Profile '{name}': coverage {out} is too old for 'jsa structure -c' (needs "
                               f"{'.'.join(map(str, coverage.MIN_COVERAGE))}+): {profile['python']} -m pip install -U coverage")
        elif ok:
            yield OK, "🎯", f"Profile '{name}': coverage {out} installed"
        else:
            yield WARN, "🎯", f"Profile '{name}': 'coverage' is not installed in its python: needed by 'jsa structure -c'"
        if _run(profile['python'], "-c", "import websocket")[0]:
            yield OK, "🌐", f"Profile '{name}': websocket-client installed"
        else:
            yield WARN, "🌐", (f"Profile '{name}': 'websocket-client' is not installed in its python: Odoo skips the tours, "
                              f"their code counts as not tested: {profile['python']} -m pip install websocket-client")
    found = plugins.find(conf)
    if found:
        yield OK, "🔌", f"{len(found)} plugin(s): {', '.join(plugins.name(p) for p in found)}"
    yield from check_leftovers(conf)
    if not conf.get('profiles'):
        yield WARN, "🦉", "No [profiles]: needed by 'jsa structure -c' and 'jsa restore --neutralize'"


def check_dumps() -> Iterator[Check]:
    zips = sorted(config.DUMPS_DIR.glob("*.zip")) if config.DUMPS_DIR.is_dir() else []
    yield OK, "🗜️", f"{len(zips)} dump(s) in {config.DUMPS_DIR}" + (f": {', '.join(z.name for z in zips[:5])}" if zips else "")
    local = restore_sql.local_versions() if zips else None
    for zip_path in zips:  # only the first lines of each dump are read
        problem = restore.version_problem(zip_path, local)
        if problem:
            yield WARN, "🐘", f"{zip_path.name}: {problem[0]} {problem[1]} ('jsa restore' refuses it until then)"


def doctor(data_dir: Path = typer.Option(config.DEFAULT_DATA_DIR, "--data-dir", help="Odoo data_dir, where the filestores are")):
    """Check that everything jsa needs is installed and configured."""
    typer.echo("🩺 Checking your setup...")
    counts = {OK: 0, WARN: 0, FAIL: 0}
    for check in (check_postgres(data_dir), check_tools(), check_config(), check_dumps(), check_disk(data_dir)):
        for level, icon, message in check:
            counts[level] += 1
            typer.echo(f"{level} {icon} {message}")
    if counts[FAIL]:
        typer.echo(f"🚑 {counts[FAIL]} problem(s) to fix, {counts[WARN]} warning(s)")
        raise typer.Exit(code=1)
    typer.echo(f"🤒 All good, with {counts[WARN]} warning(s)" if counts[WARN] else "🎉 Everything looks good")


def register(app: typer.Typer):
    app.command()(doctor)
