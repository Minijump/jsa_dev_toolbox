"""The report as text, for an AI agent: codebase_analysis/ai/, written with report.html (the user's request 2026-12-26: "an
AI will do my developments"). A folder of its own, its README.md first: one place to point an agent at.

- README.md: how to use jsa and what never to do (static/ai_guide.md);
- summary.md: Needs attention (the one of report.html), then a line per addon;
- addons/<addon>.md: everything about an addon.
Files rather than a command: an agent opens only the addon it works on, searches them all, nothing is cut, another agent
finds them later. Text rather than JSON: read as it is, by people too."""
import html
import inspect
import re
from pathlib import Path
from typing import Optional

from ..core import config, odoo
from ..core.ui import plural
from . import report, report_html, security
from .coverage import NO_REPORT, NOT_INSTALLABLE

FOLDER = "ai"
GUIDE = Path(__file__).with_name("static") / "ai_guide.md"  # package data, see pyproject.toml


def write(out_dir: Path, state: dict, summary: dict, attention: str, meta: dict, roots: list[Path] = ()):
    """`attention`: the html of report_html.needs_attention. `meta`: the one of report_html.render."""
    folder = out_dir / FOLDER
    (folder / "addons").mkdir(parents=True, exist_ok=True)
    when = f"Written by jsa on {meta['generated_at'][:16].replace('T', ' ')}{_commit(meta.get('branch'))}."
    _save(folder / "README.md", GUIDE.read_text(encoding="utf-8").format(
        date=when.removeprefix("Written by jsa on ").rstrip("."), reviewed=config.REVIEWED_FILE, out=out_dir,
        roots="\n".join(f"  - `{root}`" for root in roots) or "  - (see `config.toml`)"))
    _save(folder / "summary.md", _summary(state, summary, attention, meta, when))
    for old in (folder / "addons").glob("*.md"):  # an addon no longer in the codebase
        if old.stem not in state:
            old.unlink()
    enterprise = report.enterprise_dependencies(state)
    for name in state:
        _save(folder / "addons" / f"{name}.md", _addon(name, state, enterprise.get(name, {}), meta, when))


def _save(path: Path, text: str):
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8", newline="\n")


def _commit(branch: Optional[dict]) -> str:
    if not branch or not branch.get('commit'):
        return ""
    return (f", {'branch ' + branch['branch'] + ', ' if branch.get('branch') else ''}commit {branch['commit'][:9]}"
            + (" with uncommitted changes" if branch.get('dirty') else ""))


def as_text(page: str) -> str:
    """The html of Needs attention as markdown."""
    text = re.sub(r"<h2>.*?</h2>", "", page)
    for pattern, by in ((r'<span class="st [^>]*><b>[^<]*</b>([^<]+)</span>', r"\1:"), (r'<span class="st [^>]*><b>[^<]*</b></span>', ""),
                        (r'<span class="tag">new</span>', "(new) "), (r"</?code>", "`"), (r"<ul>", "\n"), (r"<li>", "\n- "),
                        (r"<p[^>]*>", "\n\n"), (r"</ul>", "\n"), (r"<[^>]+>", "")):
        text = re.sub(pattern, by, text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", html.unescape(text))).strip()


def _share(measure: dict, older: Optional[dict] = None) -> str:
    """older: ≈ in front, for an addon measured before a change in one it depends on."""
    value = measure.get('coverage')
    text = {None: "–", NOT_INSTALLABLE: "not installable", NO_REPORT: "no code"}.get(value, f"{value}%")
    return f"≈ {text}" if older and value is not None else text


def _open(entry: dict, reviewed: dict) -> list[dict]:
    return sorted((f for f in entry.get('security') or [] if f['id'] not in reviewed), key=lambda f: (f['file'], f['line']))


def _survivors(result: dict, reviewed: dict) -> list[dict]:
    return sorted((m for m in result.get('mutants', []) if m.get('status') == 'survived' and m['id'] not in reviewed),
                  key=lambda m: (m['file'], m['line']))


def _summary(state: dict, summary: dict, attention: str, meta: dict, when: str) -> str:
    results, outdated = meta.get('mutation') or {}, meta.get('mutation_outdated') or {}
    lines = ["# Summary", "", f"{when} {report.totals(summary)}.", "", "## Needs attention", "", as_text(attention), "",
             "## Addons", "", "Details in `addons/<addon>.md`. Mutation: the share of the changes of the code that the tests notice, "
             "of those they reach / of all. Out of date: the code changed since. ≈: measured before a change in an addon it depends "
             "on, may no longer be exact.", "",
             "| Addon | Coverage | Whole | Tests failed | Mutation | Changes not noticed | Security to review |",
             "|---|---|---|---|---|---|---|"]
    for name, entry in state.items():
        result = results.get(name)
        failed, whole = len(entry.get('failed') or []), entry.get('whole') or {}
        measured = entry.get('coverage') not in (None, NOT_INSTALLABLE)
        tests = (f"{failed} of {entry.get('tests') or 0}" + (f" (whole: {len(whole['failed'])})" if len(whole.get('failed') or []) != failed
                                                            and whole.get('failed') is not None else "")) if measured else "–"
        scores = [report_html.mutation_score(result), report_html.mutation_score_all(result)] if result else []
        lines.append("| " + " | ".join((
            name, "out of date" if name in (meta.get('coverage_outdated') or ()) else _share(entry, entry.get('older')),
            _share(whole, entry.get('older')), tests,
            "out of date" if name in outdated else ("≈ " if result and result.get('older') and scores else "") + " / ".join(f"{s}%" if s is not None else "–" for s in scores) or "–",
            str(len(_survivors(result, meta.get('reviewed_changes') or {}))) if result else "–",
            str(len(_open(entry, meta.get('reviewed') or {}))) if 'security' in entry else "–")) + " |")
    return "\n".join(lines)


def _addon(name: str, state: dict, enterprise: dict, meta: dict, when: str) -> str:
    entry, whole = state[name], state[name].get('whole') or {}
    lines = [f"# {name}", "", when, ""]
    add = lines.append

    def section(title: str, *body: str):
        lines.extend(["", f"## {title}", "", *body])

    def failures(tests: list[str], reasons: dict, otherwise: str) -> list[str]:
        out = []
        for test in tests:
            out.append(f"- `{test}`")
            why = reasons.get(test)
            out += ["  ```", *(f"  {line}" for line in why.splitlines()), "  ```"] if why else [f"  (why: {otherwise})"]
        return out

    if name in (meta.get('coverage_outdated') or ()):
        add(f"- Coverage and tests: out of date, the code changed since (`jsa coverage {name}`, or `jsa structure -c`)")
    elif entry.get('coverage') is None:
        add(f"- Coverage and tests: never measured (`jsa coverage {name}`, or `jsa structure -c`)")
    else:
        failed = len(entry.get('failed') or [])
        if entry.get('older'):
            add("- ≈ Its coverage and tests were measured before a change in an addon it depends on: they may no longer be "
                f"exact (`jsa coverage {name}`, or `jsa structure -c`)")
        add(f"- Coverage: {_share(entry)} per module, {_share(whole)} whole")
        add(f"- Tests: {plural(entry.get('tests') or 0, 'test')} run, {failed} failed per module"
            + (f", {len(whole['failed'])} failed whole" if whole.get('failed') is not None else ""))
    result, reviewed_changes = (meta.get('mutation') or {}).get(name), meta.get('reviewed_changes') or {}
    survivors = _survivors(result, reviewed_changes) if result else []
    if result and result.get('mutants'):
        counts = report_html.mutation_counts(result)
        add(f"- Mutation testing: {counts['killed']} changes noticed by the tests, {counts['survived']} not noticed"
            + (f" ({done} reviewed)" if (done := counts['survived'] - len(survivors)) else "")
            + f", {counts['not reached']} in code no test runs"
            + (f"; ≈ measured before a change in an addon it depends on (`jsa mutation {name} -v`)" if result.get('older') else ""))
    elif result:
        add("- Mutation testing: nothing to change in its code")
    else:
        late = name in (meta.get('mutation_outdated') or {})
        add(f"- Mutation testing: {'out of date, the code changed since' if late else 'never run'} (`jsa mutation {name} -v`)")
    findings, reviewed = _open(entry, meta.get('reviewed') or {}), meta.get('reviewed') or {}
    if 'security' in entry:
        done = len(entry['security'] or []) - len(findings)
        add(f"- Security review: {len(findings)} to review" + (f", {done} reviewed" if done else ""))
    add(f"- {entry.get('loc', 0):,} lines of code")

    if entry.get('note'):
        section("Why it cannot be installed", entry['note'], *(["```", entry['error'], "```"] if entry.get('error') else []))
    if entry.get('failed'):
        section("Failed tests", *failures(entry['failed'], entry.get('reasons') or {}, f"run `jsa coverage {name}`"))
    if whole.get('coverage') == NOT_INSTALLABLE and entry.get('coverage') != NOT_INSTALLABLE:
        section("With all the addons (whole)", f"Cannot be installed with them: {whole.get('note') or 'see the log'}")
    elif only := [t for t in whole.get('failed') or [] if t not in (entry.get('failed') or [])]:
        section("Failing only with all the addons (whole)", *failures(only, whole.get('reasons') or {}, "in `coverage_odoo.log`, next to this folder"))
    if entry.get('skipped'):
        section("Skipped tests", *(f"- {line.split(' ', 1)[1]}" for line in odoo.skipped_lines(entry['skipped'])))
    if entry.get('files'):
        section("Lines not covered by its tests", *(f"- `{file}`: {found}" for file, found in sorted(entry['files'].items())))
    if survivors:
        code = lambda text: f"`{' '.join(text.split())}`"
        section("Changes no test notices", "If one of these changes is made, no test fails: a test should check the result.", "",
                *(f"- {'(new) ' if m.get('new') else ''}`{m['file']}:{m['line']}` {m['function']}: "
                  f"{report_html.change_words(m, code)} (id {m['id']})" for m in survivors))
    if findings:
        before, body = meta.get('security_before'), []
        for rule in security.RULES:  # with what it looks for: what to check, and often how to fix it
            if mine := [f for f in findings if f['rule'] == rule.key]:
                body += ["", f"### {rule.title}", "", " ".join(inspect.getdoc(rule.check).split()), ""]
                body += [f"- {'(new) ' if before is not None and f['id'] not in before else ''}`{f['file']}:{f['line']}` "
                         f"{f['why']}\n  `{' '.join(f['code'].split())}` (id {f['id']})" for f in mine]
        section("Security findings to review", *body[1:])
    depends = entry.get('depends', [])
    listed = lambda names: ", ".join(names) or "none"
    section("Dependencies", f"- Custom: {listed([d for d in depends if d in state])}",
            f"- Standard: {listed([d for d in depends if d not in state])}",
            f"- Used by: {listed(sorted(n for n, e in state.items() if name in e.get('depends', [])))}",
            *([f"- Odoo enterprise modules it needs: {', '.join(enterprise)}"] if enterprise else []))
    return "\n".join(lines)
