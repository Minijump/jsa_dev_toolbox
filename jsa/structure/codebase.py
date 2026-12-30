"""structure: dependency graph, lines of code and optional test coverage of the custom addons."""
import fnmatch
import hashlib
import re
import subprocess
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

import typer

from ..core import config, odoo, pg, ui
from ..core.addons import DependencyGraph, files_digest, find_addons, read_manifests, standard_depends
from . import coverage, database, report, report_html, security

LOC_EXTENSIONS = {'.py', '.xml', '.js', '.scss', '.css', '.csv'}
LOC_EXCLUDED_DIRS = {'migrations', 'tests', 'i18n'}
MEASURE_KEYS = ('label', 'pattern', 'files')
TEST_TIMEOUT = 10  # minutes a test (or a setUpClass) may take in a coverage run, unless [codebase] test_timeout


def code_files(addon: Path) -> Iterator[Path]:
    """The files counted as code: no tests, translations, migrations."""
    for f in addon.rglob('*'):
        if f.is_file() and f.suffix.lower() in LOC_EXTENSIONS \
                and not any(part in LOC_EXCLUDED_DIRS for part in f.relative_to(addon).parts):
            yield f


def count_loc(addon: Path) -> int:
    """Lines of code of an addon, without tests, translations and migrations."""
    loc = 0
    for f in code_files(addon):
        text = f.read_text(encoding='utf-8', errors='ignore')
        if text:
            loc += text.count('\n') + 1
    return loc


# ---------- measures of config.toml: a pattern counted in the code, drawn in the trends ----------

@dataclass
class Measure:
    label: str
    regex: re.Pattern
    files: tuple[str, ...] = ()  # file name patterns ('*.py'); empty: every code file


def measures_from_config(conf: dict) -> list[Measure]:
    """[[report.measures]] of config.toml. A mistake stops the command before anything is measured."""
    def refuse(number: int, why: str):
        typer.echo(f"❌ config.toml: [[report.measures]] #{number} {why}")
        raise typer.Exit(code=1)

    measures = []
    for number, item in enumerate(conf.get('report', {}).get('measures', []), 1):
        if not isinstance(item, dict):
            refuse(number, "must be a table: label = \"...\", pattern = \"...\"")
        unknown = sorted(set(item) - set(MEASURE_KEYS))
        if unknown:
            refuse(number, f"has the key(s) {', '.join(unknown)}, which do not exist (misspelled?): use {', '.join(MEASURE_KEYS)}")
        label, pattern, files = item.get('label'), item.get('pattern'), item.get('files', [])
        if not isinstance(label, str) or not label.strip() or not isinstance(pattern, str) or not pattern:
            refuse(number, "needs a label and a pattern (a regular expression)")
        if label in (m.label for m in measures):
            refuse(number, f"has the label '{label}' of another measure")
        if label in (key for key, *_ in report_html.TREND_CHARTS):
            refuse(number, f"has the label '{label}', the name of a chart of jsa: choose another one")
        files = [files] if isinstance(files, str) else files
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            refuse(number, "files must be a list of file name patterns, e.g. [\"*.py\", \"*.xml\"]")
        try:
            regex = re.compile(pattern, re.MULTILINE)
        except re.error as e:
            refuse(number, f"('{label}'): the pattern is not a valid regular expression: {e}")
        measures.append(Measure(label.strip(), regex, tuple(files)))
    return measures


REPORT_KEYS = ('trends', 'trends_open', 'measures')


def trends_from_config(conf: dict, measures: list[Measure]) -> dict:
    """[report] trends (the charts shown, in this order) and trends_open (unfolded at first) of config.toml; the keys
    left out keep their default (every chart; TRENDS_OPEN unfolded). A mistake stops the command."""
    def refuse(why: str):
        typer.echo(f"❌ config.toml: [report] {why}")
        raise typer.Exit(code=1)

    section = conf.get('report', {})
    if not isinstance(section, dict):
        refuse("must be a table")
    unknown = sorted(set(section) - set(REPORT_KEYS))
    if unknown:
        refuse(f"has the key(s) {', '.join(unknown)}, which do not exist (misspelled?): use {', '.join(REPORT_KEYS)}")
    names = [key for key, *_ in report_html.TREND_CHARTS] + [m.label for m in measures]
    choice = {}
    for key in ('trends', 'trends_open'):
        if key not in section:
            continue
        value = section[key]
        if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
            refuse(f"{key} must be a list of chart names, e.g. [\"coverage\", \"loc\"]")
        wrong = [name for name in value if name not in names]
        if wrong:
            refuse(f"{key}: no chart named {', '.join(repr(n) for n in wrong)}. The charts: {', '.join(names)}")
        choice[key] = value
    hidden = [name for name in choice.get('trends_open', []) if 'trends' in choice and name not in choice['trends']]
    if hidden:
        refuse(f"trends_open lists {', '.join(repr(n) for n in hidden)}, which trends does not show")
    return choice


def count_measures(addons: dict[str, Path], measures: list[Measure]) -> dict[str, int]:
    """{label: matches of its pattern in the code files of all the addons}."""
    counts = dict.fromkeys((m.label for m in measures), 0)
    for addon in addons.values() if measures else ():
        for f in code_files(addon):
            wanted = [m for m in measures if not m.files or any(fnmatch.fnmatch(f.name, p) for p in m.files)]
            if wanted:
                text = f.read_text(encoding='utf-8', errors='ignore')
                for m in wanted:
                    counts[m.label] += len(m.regex.findall(text))
    return counts


def branch_of(roots: list[Path]) -> Optional[dict]:
    """The git branch the addons are on: {branch, commit, date (of the commit), dirty (uncommitted changes in the
    addons folders), commits (every commit of its history: the trend shows the recorded commits among them)}. None
    when the addons folders are not all in one git repository."""
    run = lambda *args: subprocess.run(["git", "-C", str(roots[0]), *args], capture_output=True, text=True,
                                       errors="replace", timeout=60)
    try:
        tops = {subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                               timeout=60).stdout.strip() for root in roots}
        if len(tops) != 1 or not next(iter(tops)):
            return None
        head, name, when, history = (run("rev-parse", "HEAD"), run("rev-parse", "--abbrev-ref", "HEAD"),
                                     run("log", "-1", "--format=%ct", "HEAD"), run("rev-list", "HEAD"))
        dirty = any(subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no", "--", "."],
                                   capture_output=True, text=True, timeout=60).stdout.strip() for root in roots)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if head.returncode or not when.stdout.strip().isdigit():
        return None
    return {'branch': name.stdout.strip() if name.stdout.strip() != "HEAD" else None, 'commit': head.stdout.strip(),
            'date': datetime.fromtimestamp(int(when.stdout.strip())).isoformat(timespec='seconds'), 'dirty': dirty,
            'commits': set(history.stdout.split())}


def code_date(roots: list[Path]) -> Optional[str]:
    """When the measured code was written: the last commit changing the addons folders, so that measuring an old
    commit places it in the past of the trends. None (the run is placed at its own date) when a folder is not in git
    or has uncommitted changes (of its tracked files)."""
    dates = []
    for root in roots:
        try:
            # changes of the tracked files only: Python's __pycache__ is not a change of the code
            status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no", "--", "."],
                                    capture_output=True, text=True, timeout=60)
            log = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%ct", "--", "."],
                                 capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if status.returncode or status.stdout.strip() or log.returncode or not log.stdout.strip().isdigit():
            return None
        dates.append(datetime.fromtimestamp(int(log.stdout.strip())))  # local time, like the date of the runs
    return max(dates).isoformat(timespec='seconds') if dates else None


def enterprise_modules(conf: dict) -> Optional[set[str]]:
    """Names of the Odoo enterprise modules: the addons of the `enterprise` folder of the profiles.
    None when no profile has an (existing) enterprise folder: enterprise dependencies cannot be flagged."""
    folders = [Path(p['enterprise']).expanduser() for p in conf.get('profiles', {}).values()
               if isinstance(p, dict) and p.get('enterprise')]
    folders = [f for f in folders if f.is_dir()]
    return {addon.name for addon in find_addons(folders)} if folders else None


# ---------- only re-run what changed ----------


def fingerprints(addons: dict[str, Path], graph: DependencyGraph, own: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Changes when the addon or one of its custom dependencies changes. own: their files_digest, when already read."""
    own = own or {name: files_digest(path) for name, path in addons.items()}
    return {name: hashlib.sha256("".join(own[d] for d in sorted(graph.closure([name]) & own.keys())).encode()).hexdigest()
            for name in addons}


TESTS_RE = re.compile(r"(?<!static/)\btests\b")
OWN_TESTS_RE = re.compile(r"(?:import|from)\b.*\btests\b|(?<!static/)\btests\b[/'\"]")


def code_of(addons: dict[str, Path], graph: DependencyGraph, own: Optional[dict[str, str]] = None) -> dict[str, dict]:
    """The code of each addon, recorded with its measures (report.code_changed compares two):
    - fingerprint: its files and those of its custom dependencies;
    - own: its files;
    - needs: its files, and those of its custom dependencies without their tests/ folder. Odoo does not load the tests
      of a dependency to test an addon: a test added there changes nothing above (checked in Odoo 17 and 19). Unless one
      of these addons names that folder (from odoo.addons.sale.tests.common import ..., a data file): it counts then."""
    own = own or {name: files_digest(path) for name, path in addons.items()}
    without_tests = {name: files_digest(path, but="tests") for name, path in addons.items()}
    uses = {name: set() for name in addons}  # the addons whose tests folder an addon names, itself when it loads its own
    for name, path in addons.items():
        for f in path.rglob('*'):
            if f.suffix in ('.py', '.xml', '.csv') and f.is_file():
                lines = [line for line in f.read_text(encoding='utf-8', errors='ignore').splitlines() if TESTS_RE.search(line)]
                uses[name] |= {word for line in lines for word in re.findall(r"\w+", line)} & addons.keys() - {name}
                if f.relative_to(path).parts[0] != 'tests' and any(OWN_TESTS_RE.search(line) for line in lines):
                    uses[name].add(name)
    prints, found = fingerprints(addons, graph, own), {}
    for name in addons:
        closure = sorted(graph.closure([name]) & own.keys())
        used = {name}.union(*(uses[other] for other in closure))
        needs = [own[dep] if dep in used else without_tests[dep] for dep in closure]
        found[name] = {'fingerprint': prints[name], 'own': own[name],
                       'needs': hashlib.sha256("\n".join(needs).encode()).hexdigest()}
    return found


# why an addon is measured again, said before running (the user, 2026-12-26: "sometimes it ran everything back, sometimes
# only the unmeasured"). First what concerns every addon, then the addon itself
NEVER = "never measured"
ODOO_CHANGED = "Odoo (or enterprise) changed since their last measure"
RULES_CHANGED = "jsa measures differently since its last update"
FORCED = "up to date, measured again anyway"
WHY = {'schema': RULES_CHANGED, 'coverage_rules': RULES_CHANGED, 'profile': "last measured with another profile",
       'standard_version': ODOO_CHANGED}
NOT_THEIRS = (ODOO_CHANGED, report.DEPENDENCY)  # what changed is not the addon itself: not measured with --changed


def out_of_date(last: dict, key: dict) -> list[str]:
    """Why the last coverage of an addon cannot be reused, what concerns every addon first; [] when it can: measured on
    the same code, with the same profile, Odoo and rules (without -c, `key` holds the code only)."""
    if last.get('coverage') is None:
        return [NEVER]
    return [why for field, why in WHY.items() if field in key and last.get(field) != key[field]] + (
        [why] if (why := report.code_changed(last, key)) else [])


def to_run(reasons: dict[str, list[str]], changed_only: bool = False, forced: Optional[str] = None) -> tuple[dict, list]:
    """({addon to measure: why}, the addons left as they are by --changed), from why each one is out of date."""
    why = {name: next((r for r in found if not (changed_only and r in NOT_THEIRS)), forced)
           for name, found in reasons.items()}
    return ({name: reason for name, reason in why.items() if reason},
            [name for name, found in reasons.items() if found and not why[name]])


def say_what_runs(icon: str, title: str, names: list[str], why: dict[str, str], left: list[str] = ()):
    """Which of the addons `names` are measured now, and why: `why` = {addon to measure: the reason}, `left` those out of
    date that --changed does not measure."""
    who = names[0] if len(names) == 1 else ui.plural(len(names), 'addon')
    if not why:
        typer.echo(f"♻️ {title}, {who}: " + (f"none changed itself, nothing to measure ({len(left)} out of date, measured "
                                             "without --changed)" if left else
                                             "up to date, nothing to measure (--force measures again)"))
        return
    kept = len(names) - len(why) - len(left)
    typer.echo(f"{icon} {title}, {who}: " + (f"{kept} up to date, " if kept else "")
               + (f"{len(left)} left as they are (--changed), " if left else "") + f"{len(why)} to measure")
    for reason in dict.fromkeys(why.values()):
        found = [name for name in names if why.get(name) == reason]
        typer.echo(f"   {reason}: {'all of them' if len(found) == len(names) > 1 else ', '.join(found)}")


# ---------- command ----------


def structure(
    coverage_enabled: bool = typer.Option(False, "--coverage", "-c", help="Run the tests of the addons under coverage: "
                                          "each addon alone with its dependencies (per module), then all together (whole)"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="Profile key from config.toml [profiles] running "
                                          "the tests with --coverage (by default: the only one running the Odoo version "
                                          "of your addons)"),
    standard_tests: bool = typer.Option(False, "--standard-tests", help="With -c: also run the tests of the standard modules "
                                        "your addons need, with your addons installed, like odoo.sh (in the whole run; long)"),
    with_mutation: bool = typer.Option(False, "--mutation", help="Also run jsa mutation first, on the same addons as "
                                       "without a name: \\[mutation] addons of config.toml, else every addon (Linux / WSL)"),
    force: bool = typer.Option(False, "--force", "-f", help="With -c or --mutation: also measure the addons whose last "
                               "measure is up to date"),
    changed: bool = typer.Option(False, "--changed", help="With -c or --mutation: only measure the addons whose own code "
                                 "changed (or never measured). Those that depend on them keep their last values, marked "
                                 "≈ in the report; no whole run with -c"),
    database_name: Optional[str] = typer.Option(None, "--database", "-d", help="Also scan this database (read only): "
                                                "what it holds that the code does not, its enterprise modules, its "
                                                "groups and access rights"),
    with_code: bool = typer.Option(False, "--compare", help="With -d: also install the same modules from the code in a "
                                   "temporary database and list the records of the modules that differ (minutes)"),
    open_it: bool = typer.Option(False, "--open", "-o", help="Open the report in the browser when it is ready"),
):
    """Generate the structure of the custom codebase (addons folders from config.toml).

    With --coverage / -c, also run the tests of the addons under coverage (creates and drops temporary databases),
    two ways: each addon alone on a database with only its dependencies (per module: catches missing dependencies),
    then all of them together (whole: like production, catches what breaks only with the others). Per module, the
    addons whose last measure is up to date (same code, same Odoo commit) keep it; the whole run is made again when
    anything changed.
    """
    conf = config.load_config()
    measures = measures_from_config(conf)
    trends = trends_from_config(conf, measures)
    test_timeout(conf, warn=True)  # checked before anything runs
    roots = config.addons_roots(conf)
    missing = [str(r) for r in roots if not r.is_dir()]
    if not roots or missing:
        typer.echo(f"❌ Set [codebase] addons_roots in {config.settings_file()} to existing folders"
                   + (f" (not found: {', '.join(missing)})" if missing else ""))
        raise typer.Exit(code=1)
    if standard_tests and not coverage_enabled:
        typer.echo("❌ --standard-tests needs --coverage/-c.")
        raise typer.Exit(code=1)
    if force and not (coverage_enabled or with_mutation):
        typer.echo("❌ --force needs -c or --mutation: nothing is measured without them.")
        raise typer.Exit(code=1)
    if changed and (force or standard_tests or not (coverage_enabled or with_mutation)):
        typer.echo("❌ --changed goes with -c or --mutation, without --force nor --standard-tests.")
        raise typer.Exit(code=1)
    if with_code and not database_name:
        typer.echo("❌ --compare needs -d <database>.")
        raise typer.Exit(code=1)
    if database_name and not pg.exists(database_name):
        typer.echo(f"❌ No database '{database_name}' (jsa list shows them)")
        raise typer.Exit(code=1)
    if with_mutation:
        from . import mutation  # it imports this module
        mutation.require_linux()
        names = mutation.addons_of(conf)  # checked before anything runs
    if coverage_enabled or with_mutation or database_name:
        profile = profile or profile_of_addons(conf, roots)
    coverage_profile = coverage_profile_of(profile, conf) if coverage_enabled else None
    failed = mutation.measure_addons(conf, names, profile, force=force, changed_only=changed) if with_mutation else []
    if database_name:  # saved: the report shows the last database scanned (also when made again without -d)
        database.scan(database_name, profile, config.load_profile(profile, conf), roots, config.ANALYSIS_DIR, with_code)
    analyse(conf, roots, config.ANALYSIS_DIR, profile, coverage_profile,
            force or standard_tests, standard_tests, measures, trends,  # --standard-tests: a full run is asked for
            changed_only=changed)
    if open_it:
        open_report()
    else:
        typer.echo("   Open it with: jsa report")
    if failed:
        typer.echo(f"❌ jsa mutation could not measure: {', '.join(failed)}")
        raise typer.Exit(code=1)


def test_timeout(conf: dict, warn: bool = False) -> float:
    """[codebase] test_timeout of config.toml: the minutes a test, or the setUpClass of a test class, may take in a
    coverage run before it is stopped and fails (default TEST_TIMEOUT; see odoo.install). `warn`: say when the key
    is in another table, where it is not read (in TOML, a key written after a [table] belongs to that table)."""
    if warn:
        elsewhere = [path for path in _tables_with(conf, 'test_timeout') if path != 'codebase']
        if elsewhere:
            typer.echo(f"⚠️ config.toml: test_timeout is in {', '.join(f'[{p}]' if p else 'no table' for p in elsewhere)}, "
                       "where it is not read: put it under [codebase] (a key written after a [table] belongs to it)")
    value = conf.get('codebase', {}).get('test_timeout', TEST_TIMEOUT)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        typer.echo("❌ config.toml: [codebase] test_timeout is the minutes a test may take, e.g. test_timeout = 10")
        raise typer.Exit(code=1)
    return float(value)


def _tables_with(table: dict, key: str, path: str = "") -> list[str]:
    """The tables of config.toml holding `key` ('' for the top of the file, 'profiles.19' for a profile)."""
    found = [path] if key in table else []
    for name, value in table.items():
        if isinstance(value, dict):
            found += _tables_with(value, key, f"{path}.{name}" if path else name)
    return found


def profile_of_addons(conf: dict, roots: list[Path]) -> str:
    """The profile measuring the addons when -p is not given (the user's request 2026-11-27, like jsa backfill): the
    only one of config.toml whose Odoo has the version the addons' manifests are written for. Stops when there is
    none or several."""
    version = odoo.written_for(read_manifests(find_addons(roots), warn=False))
    found = odoo.profiles_running(version, conf) if version else []
    if len(found) != 1:
        why = ('no manifest of your addons says for which Odoo version it is written (version = "19.0.1.0.0")'
               if version is None else f"several profiles ({', '.join(found)}) run Odoo {version}, the version of "
               f"your addons" if found else f"no profile of config.toml runs Odoo {version}, the version of your addons")
        typer.echo(f"❌ Which profile? {why}: give one with -p <profile>")
        raise typer.Exit(code=1)
    typer.echo(f"🔧 Profile '{found[0]}': it runs Odoo {version}, the version of your addons (-p to choose another)")
    return found[0]


def coverage_profile_of(name: str, conf: dict) -> dict:
    """The profile that runs the tests under coverage. Stops when 'coverage' is not installed in its python, or too
    old to report each function apart (coverage.MIN_COVERAGE)."""
    profile = config.load_profile(name, conf)
    found = subprocess.run([profile['python'], "-c", "import coverage; print(coverage.__version__)"],
                           capture_output=True, text=True)
    if found.returncode != 0:
        typer.echo(f"❌ 'coverage' is not installed in the python of profile '{name}' ({profile['python']}): "
                   f"install it there with: {profile['python']} -m pip install coverage")
        raise typer.Exit(code=1)
    if coverage.too_old(found.stdout.strip()):
        typer.echo(f"❌ coverage {found.stdout.strip()} in the python of profile '{name}' is too old (jsa counts the code "
                   f"inside functions: {'.'.join(map(str, coverage.MIN_COVERAGE))} or later): "
                   f"{profile['python']} -m pip install -U coverage")
        raise typer.Exit(code=1)
    return profile


def analyse(conf: dict, roots: list[Path], out_dir: Path, profile: Optional[str] = None,
            coverage_profile: Optional[dict] = None, force: bool = False, standard_tests: bool = False,
            measures: list[Measure] = (), trends: Optional[dict] = None, all_or_nothing: bool = False,
            overview: bool = True, changed_only: bool = False) -> Optional[dict]:
    """What 'jsa structure' does: the report of the addons of `roots`, written in `out_dir` (state.json,
    report.html), with their tests run under coverage when `coverage_profile` (named `profile`) is given: per module
    (each addon alone) and whole (all together, kept under 'whole' in the state of each addon).
    `all_or_nothing` (whole): an addon that cannot install makes them all not installable together, as in production,
    instead of being left out and the others tried again (jsa backfill); the measures per module stay.
    `overview`: the totals and the report's path in the terminal (jsa structure); the other commands making the
    report say only their own work (the user's rule 2026-12-25, see report.write_reports).
    `changed_only` (--changed): only the addons whose own code changed are measured, per module, without the whole run;
    the others keep their last measure.
    Returns the record of the run (what jsa backfill keeps of a commit), None when nothing was measured."""
    reviewed = security.load_reviewed(config.REVIEWED_FILE)  # a mistake there stops before anything is measured
    reviewed_changes = security.load_reviewed(config.REVIEWED_FILE, 'mutation')
    off = security.switched_off(conf)  # [security] skip of config.toml
    written = code_date(roots)  # before Odoo runs
    found = find_addons(roots)
    manifests = read_manifests(found)
    addons = {a.name: a for a in found if a.name in manifests}  # a manifest that cannot be read: left out, said
    dependencies = {name: m.get('depends', []) for name, m in manifests.items()}
    loc = {name: count_loc(path) for name, path in addons.items()}
    std_depends = standard_depends(coverage_profile) if coverage_profile else {}
    graph = DependencyGraph({**std_depends, **dependencies}, custom=addons)
    code = code_of(addons, graph)

    # the last measure of each addon: of the last report, else the one kept when its code changed (or when it was not in
    # the codebase: another branch), shown again when the code is back
    last = {**report.load_state(out_dir, 'kept')[0],
            **{name: e for name, e in report.load_state(out_dir)[0].items() if e.get('coverage') is not None}}
    # 'older': the code it was measured on, when an addon it depends on changed since
    last = {name: {**{k: v for k, v in e.items() if k != 'older'}, **(e.get('older') or {})} for name, e in last.items()}
    state_extra = {name: {**code[name], 'schema': report.SCHEMA} for name in addons}
    results: dict[str, Optional[coverage.Result]] = {}  # per module
    whole: dict[str, dict] = {}  # all the addons together: 'whole' in the state of each addon
    run = None  # set when addons are measured now
    standard = None  # results of the tests of the standard modules, when run now

    def keep(name: str):
        """Show the last measure of an addon, with what it was made with."""
        prev = last[name]
        results[name] = coverage.Result.from_state(prev)
        state_extra[name].update({k: prev.get(k) for k in ('profile', 'standard_version', 'coverage_rules', 'odoo')})
        if report.code_changed(prev, code[name]):
            state_extra[name]['older'] = {k: prev.get(k) for k in code[name]}
        if prev.get('whole'):
            whole[name] = prev['whole']

    if not coverage_profile:
        # no measure: the last one is shown, but for the addons whose own code changed since
        for name in addons:
            if set(out_of_date(last.get(name, {}), state_extra[name])) <= {report.DEPENDENCY}:
                keep(name)
            else:
                results[name] = None
    else:
        key = {'profile': profile, 'standard_version': odoo.source_version(coverage_profile), 'coverage_rules': coverage.RULES}
        odoo_version = odoo.major_version(coverage_profile)
        for name in addons:
            # 'odoo' is kept out of the key: a reused measure was taken on the same Odoo (same standard_version)
            state_extra[name].update(key, odoo=odoo_version)
        installable = {name: path for name, path in addons.items() if manifests[name].get('installable', True)}
        together: dict[str, coverage.Result] = {}
        for name in addons.keys() - installable.keys():
            results[name] = together[name] = coverage.Result(coverage.NOT_INSTALLABLE, note="marked as not installable")
        # per module: an addon whose last result is up to date keeps it. whole: the addons interact, any change runs it
        # again, also an addon added or removed (`all_code`)
        forced = f"{FORCED} ({'--standard-tests' if standard_tests else '--force'})" if force else None
        why, left = to_run({name: out_of_date(last.get(name, {}), state_extra[name]) for name in sorted(installable)},
                           changed_only, forced)
        for name in installable.keys() - why.keys():
            keep(name)
        to_measure = {name: installable[name] for name in why}
        all_code = hashlib.sha256("".join(f"{name}={code[name]['fingerprint']}\n" for name in sorted(installable)).encode()).hexdigest()
        kept_whole = {name: last[name].get('whole') for name in installable.keys() - why.keys()}
        # (without 'all_code': measured by jsa 0.55 or older, trusted)
        same_addons = all(w and w.get('all_code', all_code) == all_code for w in kept_whole.values())
        run_whole = not changed_only and bool(to_measure or not same_addons)
        if overview and (why or same_addons or changed_only):
            say_what_runs("📊", "Coverage", sorted(installable), why, left)
        if not to_measure and not run_whole:
            if not changed_only:
                together.update({name: coverage.Result.from_state(w) for name, w in kept_whole.items()})
        else:
            log_file = out_dir / "coverage_odoo.log"
            typer.echo((f"📊 Measuring the coverage per module ({ui.plural(len(to_measure), 'addon')}, each alone with its "
                        "dependencies)" + (f", then whole (the {len(installable)} addons together)" if run_whole else "")
                        if to_measure else
                        "📊 Coverage: each addon is up to date, but not the whole run (an addon was added, removed or "
                        "measured with --changed since): measured whole again")
                       + f"; each test and setUpClass {test_timeout(conf):g} min at most (Odoo log: {log_file})")
            if to_measure:
                measured, _ = coverage.measure(to_measure, graph, coverage_profile, "isolated", log_file,
                                               time_limit=test_timeout(conf))
                results.update(measured)
            if run_whole:
                typer.echo(f"🧩 Whole: the {len(installable)} addons installed and tested together")
                found, standard = coverage.measure(installable, graph, coverage_profile, "whole", log_file,
                                                   standard_tests=standard_tests, append=bool(to_measure),
                                                   time_limit=test_timeout(conf), all_or_nothing=all_or_nothing)
                together.update(found)
            run = {'profile': profile, 'odoo': odoo_version, **({'changed_only': True} if changed_only else {})}
            if written:
                run['code_date'] = written
        problem = lambda r: r.coverage == coverage.NOT_INSTALLABLE or r.failures
        for name in sorted(addons):
            alone, other = results[name], together.get(name)
            if problem(alone) and name not in left:
                typer.echo(f"⚠️ {name}: {coverage.describe(alone)}")
            if other and problem(other) and coverage.describe(other) != coverage.describe(alone):
                typer.echo(f"⚠️ {name}, with all the addons (whole): {coverage.describe(other)}")
        lacking = [(name, why) for name, r in results.items() for why in r.skipped.values() if odoo.BROWSER_RE.search(why)]
        if lacking:
            typer.echo(f"⚠️ {ui.plural(len(lacking), 'browser test')} (tours) skipped in "
                       f"{ui.plural(len({name for name, _ in lacking}), 'addon')}: {', '.join(sorted({w for _, w in lacking}))}. "
                       "'jsa doctor' says what to install, then measure again with --force")
        # their tests never ran: 0% covered, weighed with what coverage would have measured in them
        unweighed = {name: addons[name] for name in addons
                     if any(r and r.coverage == coverage.NOT_INSTALLABLE and not r.statements
                            for r in (results[name], together.get(name)))}
        if unweighed:
            for name, statements in coverage.never_run(unweighed, coverage_profile).items():
                for table in (results, together):
                    if name in table and table[name].coverage == coverage.NOT_INSTALLABLE and not table[name].statements:
                        table[name] = replace(table[name], statements=statements, covered=0)
        # the whole run in the state: no uncovered lines (the page shows those of the measure per module)
        whole.update({name: {**{k: v for k, v in asdict(r).items() if k != 'files'}, 'all_code': all_code}
                      for name, r in together.items()})

    for name, measure in whole.items():  # added after the cache decisions, like what follows
        state_extra[name]['whole'] = measure
    # direct dependencies on Odoo enterprise (None: not checked). Added last: not part of the cache key above
    enterprise = enterprise_modules(conf)
    for name in addons:
        state_extra[name]['enterprise'] = None if enterprise is None else sorted(set(dependencies[name]) & enterprise)
    # the places to review for security, read in the code (seconds): every run, with or without -c; none when every
    # rule is switched off
    if len(off) < len(security.RULES):
        findings, unreadable = security.scan(addons, code_files, off)
        for name in addons:
            state_extra[name]['security'] = [asdict(f) for f in findings if f.addon == name]
        if unreadable:
            typer.echo(f"⚠️ Security review: {len(unreadable)} python file(s) not read (syntax error): "
                       + ", ".join(unreadable[:3]) + (", ..." if len(unreadable) > 3 else ""))

    if standard:
        failed = sum(len(r['failed']) for r in standard.values())
        typer.echo(f"{'⚠️' if failed else '✅'} Standard modules: {sum(r['tests'] for r in standard.values())} test(s) "
                   f"in {len(standard)} module(s), {failed} failed")
    # the last measures not shown: their code changed, or the addon is not here (another branch)
    kept = {name: {k: v for k, v in entry.items() if k not in ('loc', 'depends', 'enterprise', 'security')}
            for name, entry in last.items() if results.get(name) is None}
    return report.write_reports(loc, dependencies, results, out_dir, state_extra, run, standard,
                                count_measures(addons, measures), trends, reviewed, reviewed_changes, off, branch_of(roots),
                                overview, kept, roots)


def open_report():
    """Open the last report of 'jsa structure' in the browser."""
    path = config.ANALYSIS_DIR / report.REPORT_FILE
    if not path.exists():
        typer.echo("❌ No report yet: run 'jsa structure' first")
        raise typer.Exit(code=1)
    ui.open_file(path)


def register(app: typer.Typer):
    app.command()(structure)
    app.command("report")(open_report)
