"""The codebase report page: one self-contained HTML file (no network, no external library).

Sections (the user's layout, 2026-12-25: one place per question): totals, what needs attention (open), then folded
the security review by rule (security.py), the tests of the standard modules, the database; then one sortable table
of the addons whose line holds everything about it (tests, uncovered lines, the changes of jsa mutation no test
notices, its security findings, its enterprise modules, its dependencies), the dependency graph (with or without
standard modules) and the trend of the commits recorded by jsa backfill. How the mutation scores are computed: a
pop-up (one for the page), opened from the line of any measured addon.
Coverage is a continuous color from red (0%) to green (100%). States use a symbol + a label, never the color alone.
Its styles and scripts are in static/ (report.css, report.js, graph.css; database.css, database.js for jsa structure
-d), read once into CSS, JS, GRAPH_CSS, DB_CSS, DB_JS and written into the page as they are.
"""
import json
import math
import re
from collections import Counter
from datetime import datetime
from html import escape as E
from pathlib import Path
from typing import Optional

from ..core.ui import plural
from . import database, mutants, report, security
from .coverage import NO_REPORT, NOT_INSTALLABLE

STATIC = Path(__file__).with_name("static")  # the styles and scripts of the page (package data, see pyproject.toml)


def static(name: str) -> str:
    """A style or script of the page, as written in its file (read as text: the same line endings everywhere)."""
    return (STATIC / name).read_text(encoding="utf-8")


# status: (label, symbol, css class)
STATUS = {
    'not_installable': ("Not installable", "✖", "critical"),
    'failing': ("Failing tests", "⚠", "serious"),
    'no_tests': ("No tests", "○", "muted"),
    'ok': ("Tests pass", "✔", "good"),
    'not_measured': ("Not measured", "–", "muted"),
}
STATUS_RANK = {name: rank for rank, name in enumerate(STATUS)}
def coverage_color(coverage: float) -> str:
    """Continuous scale from red (0%) through yellow to green (100%): graph nodes, table meters and legend."""
    return f"hsl({round(1.2 * max(0, min(100, coverage)))},55%,58%)"


# style of the dependency graph, relative to the <svg class="dg">: also embedded in the downloaded image
GRAPH_CSS = static("graph.css")

CSS = static("report.css")

JS = static("report.js")


def _status_html(name: str) -> str:
    label, symbol, css = STATUS[name]
    return f'<span class="st {css}"><b>{symbol}</b>{label}</span>'


def _percent(measure: dict) -> Optional[str]:
    """'72%' of a measure (per module, or whole), '0%' when its tests never ran (not installable, counted as 0% in the
    total), None when there is no percentage."""
    coverage = measure.get('coverage')
    if coverage == NOT_INSTALLABLE:
        return "0%" if measure.get('statements') else None
    return f"{coverage}%" if isinstance(coverage, int) and coverage >= 0 else None


# in front of the values of an addon measured before a change in one it depends on (the user, 2026-12-30: shown, not hidden)
OLDER = '<span class="older" title="Measured before a change in an addon it depends on: may no longer be exact">≈</span> '


def _older(measure: Optional[dict]) -> str:
    return OLDER if measure and measure.get('older') else ''


def _coverage_html(entry: dict, change: Optional[int] = None) -> str:
    """The coverage per module (a meter, its change since the report compared with), then the whole one."""
    coverage, whole = entry.get('coverage'), _percent(entry.get('whole') or {})
    whole = f'<span class="whole" title="With all the addons installed and tested together">whole {whole}</span>' if whole else ""
    change = (f' <span class="{"pos" if change > 0 else "neg"}" title="Since the report compared with">{change:+d}</span>'
              if change else "")
    if coverage == NOT_INSTALLABLE and entry.get('statements'):
        return _older(entry) + '<span class="muted" title="Its tests never ran: counted as 0% in the total">0%</span>' + whole
    if coverage is None or coverage == NOT_INSTALLABLE:
        return '<span class="muted">–</span>' + whole
    if coverage == NO_REPORT:
        return '<span class="muted">no python code</span>'
    return (f'{_older(entry)}<span class="cov"><span class="meter"><span style="width:{coverage}%;background:{coverage_color(coverage)}"></span>'
            f'</span>{coverage}%{change}</span>{whole}')


def _tests_html(entry: dict, newly: int = 0, outdated: bool = False) -> str:
    """Status, tests and failures in one cell (the user, 2026-11-26: they were in three columns): per module, `newly`
    failing since the report compared with, then the whole run when it differs. outdated: the last measure was made on
    other code (not shown)."""
    status = report.status(entry)
    if status == 'not_measured' and outdated:
        return ('<span class="st muted" title="Its code changed since its tests were run: no coverage until measured '
                'again (or until the code is back)"><b>–</b>out of date</span>')
    if status == 'not_measured':
        return '<span class="st muted"><b>–</b>not measured</span>'
    if status == 'not_installable':
        return _older(entry) + '<span class="st critical"><b>✖</b>not installable</span>'
    tests, failed, whole = entry.get('tests') or 0, entry.get('failed') or [], entry.get('whole') or {}
    together = whole.get('failed')
    if whole.get('coverage') == NOT_INSTALLABLE:
        line = 'whole: not installable'
    elif together is not None and sorted(together) != sorted(failed):
        line = f'whole: {len(together)} failed'  # a test failing only with all the addons, or passing only with them
    else:
        line = ''
    line = (f'<span class="whole{" bad" if status == "failing" and not failed else ""}" title="With all the addons '
            f'installed and tested together">{line}</span>') if line else ''
    if failed:
        main = (f'<span class="st serious"><b>⚠</b>{len(failed)} of {tests} failed</span>'
                + (f' <span class="neg" title="Failing since the report compared with">+{newly}</span>' if newly else ''))
    elif tests:
        main = f'<span class="st good"><b>✔</b>{tests} passed</span>'
    else:
        main = '<span class="st muted"><b>○</b>no tests</span>'
    skipped = len(entry.get('skipped') or {})
    return _older(entry) + main + line + (f'<span class="whole" title="Not run, not counted: why in the details">{skipped} skipped</span>'
                          if skipped else '')


def _tip(entry: dict, mutation: Optional[dict] = None, outdated: bool = False, coverage_outdated: bool = False) -> str:
    """Tooltip of an addon in the graph. mutation: the result of its last jsa mutation on today's code; outdated:
    its result was measured on other code (not shown), coverage_outdated: the same for its coverage."""
    state = report.status(entry)
    parts = ["coverage out of date (its code changed since)" if state == 'not_measured' and coverage_outdated
             else STATUS[state][0].lower()]
    if isinstance(entry.get('coverage'), int) and entry['coverage'] >= 0:
        whole = _percent(entry.get('whole') or {})
        parts.append(f"{'≈ ' if entry.get('older') else ''}{entry['coverage']}% coverage" + (f" (whole {whole})" if whole else ""))
    if state in ('ok', 'failing'):
        tests = entry.get('tests', 0)
        parts.append(f"{tests} test{'s' if tests != 1 else ''}" + (f", {len(entry['failed'])} failed" if entry.get('failed') else ""))
    if mutation and mutation_score_all(mutation) is not None:
        reached = mutation_score(mutation)
        parts.append(f"{'≈ ' if mutation.get('older') else ''}mutation score {mutation_score_all(mutation)}% of all the changes"
                     + (f" ({reached}% of those reached)" if reached is not None else ""))
    elif mutation:  # measured: nothing jsa changes in its code
        parts.append("jsa mutation: nothing to change in its code")
    elif outdated:
        parts.append("jsa mutation: out of date (its code changed since)")
    if entry.get('older') or (mutation or {}).get('older'):
        parts.append("≈ measured before a change in an addon it depends on")
    return ", ".join(parts + [f"{entry.get('loc', 0):,} lines"])


def _delta(new, old, unit: str = "", decimals: int = 0, compared: str = "the previous report", short: bool = False) -> str:
    """'+300 since last run' ('+1' when short), the exact comparison in its tooltip; '' when nothing changed."""
    if new is None or old is None or new == old:
        return ""
    text = f"{new - old:+,.{decimals}f}{unit}" + ("" if short else " since last run")
    return f'<span title="Compared with {E(compared)}">{text}</span>'


def _tiles(summary: dict, old: Optional[dict], earlier: list[dict] = (), enterprise_modules: list[str] = ()) -> str:
    """`old`: the summary of the previous report, for what does not depend on the tests (addons, lines of code).
    `earlier`: the runs before this one, for the measures (none when this report did not measure anything): each is
    compared with the most recent recorded commit (jsa backfill) that has it.
    Each tile: a label, the value (per module), at most two short lines (the change since the last run, the value
    whole: all the addons installed and tested together). `enterprise_modules`: the Odoo enterprise modules the
    addons depend on directly (every one they need: one needed through another addon is that addon's direct one),
    named in their tile (the user, 2026-12-25: the section listing them was removed)."""
    old = old or {}
    last = lambda key: next((r[key] for r in reversed(earlier) if r.get(key) is not None), None)
    measure = lambda key, unit="", decimals=0, short=False: _delta(summary.get(key), last(key), unit, decimals,
                                                                   "the most recent recorded commit", short)
    report_delta = lambda key: _delta(summary[key], old.get(key))
    with_change = lambda text, change: text + (f" ({change})" if change else "")
    whole = lambda key, text: (with_change(f"whole: {text.format(summary[key])}", measure(key, " pts" if "%" in text else "",
                                                                                         1 if "%" in text else 0, True))
                               if summary.get(key) is not None else "")
    coverage = f"{summary['coverage']:.0f}%" if summary['coverage'] is not None else "–"
    passed = summary['tests'] - summary['failed']
    enterprise = summary.get('enterprise')
    named = ", ".join(enterprise_modules)
    need = ((f"addons using {named}" if len(named) <= 40 else f"addons using {plural(len(enterprise_modules), 'module')}")
            if enterprise_modules else "addons using it directly")
    ent_tip = ("Addons depending directly on an Odoo enterprise module (the others needing one through them say so in "
               "their line of the table)" + (f". The modules: {named}" if named else ""))
    tiles = [
        ("Addons", f"{summary['addons']}", [report_delta('addons')]),
        ("Lines of code", f"{summary['loc']:,}", [report_delta('loc'), "excl. tests, po, migrations"]),
        ("Coverage", coverage, [measure('coverage', " pts", 1), whole('coverage_whole', "{:.0f}%")],
         "Branch coverage of the code inside functions, per module: each addon alone with its dependencies and its own "
         "tests. Whole: all the addons installed and tested together"),
        ("Tests passed", f"{passed:,} / {summary['tests']:,}" if summary['tests'] else "–",
         [with_change(f"{summary['failed']} failed", measure('failed', short=True)), whole('failed_whole', "{} failed")],
         "Per module, the skipped tests not counted; whole: the tests failing with all the addons installed together"),
        ("Not installable", f"{summary['not_installable']}", [measure('not_installable'), whole('not_installable_whole', "{}")],
         "Per module (alone with its dependencies); whole: with all the addons"),
        ("Enterprise dependencies", "–" if enterprise is None else f"{enterprise}",
         ["no enterprise folder in config.toml"] if enterprise is None else [report_delta('enterprise'), need],
         *(() if enterprise is None else (ent_tip,))),
    ]
    return '<div class="tiles">' + "".join(
        f'<div class="tile"{f" title={chr(34)}{E(tip[0])}{chr(34)}" if tip else ""}><div class="label">{label}</div>'
        f'<div class="value">{value}</div>' + "".join(f'<div class="sub">{line}</div>' for line in lines if line) + '</div>'
        for label, value, lines, *tip in tiles) + '</div>'


def _part(key: str, title: str, summary: str, body: str, is_open: bool = False) -> str:
    """A section of the page that folds, with a summary of its content (the security review, the tests of the
    standard modules, the database). A link to #key opens it."""
    return (f'<details class="part" id="{key}"{" open" if is_open else ""}><summary><h2>{E(title)}</h2>'
            f'<span class="psum">{summary}</span></summary><div class="pbody">{body}</div></details>')


def _section(key: str, title: str, summary: str, body: str) -> str:
    """A section that does not fold, with a summary of its content next to its title (Needs attention, the trend:
    the user, 2026-12-25)."""
    return (f'<section id="{key}"><div class="shead"><h2>{E(title)}</h2><span class="psum">{summary}</span></div>'
            f'<div class="sbody">{body}</div></section>')


def _attention(state: dict, summary: dict, old_summary: Optional[dict], diff: Optional[dict], since: Optional[str],
               standard: Optional[dict] = None, findings: tuple = ({}, 0), survivors: Optional[dict] = None,
               scan: Optional[dict] = None, stale_changes: list[str] = ()) -> str:
    """Needs attention, on top, open, not folding: what got worse since the report compared with (tagged new,
    first), then what is still wrong, and what got better in one line. `findings`: ({rule title: count} of the
    security findings new since then and not reviewed, how many are gone); `survivors`: {addon: count} of the changes
    no test notices, new since the previous 'jsa mutation' of that addon and not reviewed (links to the line of the
    addon in the table, where they are). `stale_changes`: the [[mutation]] ids of reviewed.toml matching no change the
    tests miss anymore (they can go)."""
    diff, new = diff or {}, '<span class="tag">new</span>'
    names = lambda tests, fresh=(): ", ".join(f"{new if t in fresh else ''}<code>{E(t)}</code>" for t in tests)
    newly, newly_whole = dict(diff.get('newly_failing', [])), dict(diff.get('newly_failing_whole', []))
    broken = set(diff.get('could_to_cant', [])) | set(diff.get('added', []))
    items = []  # (something new in it, html)
    for name, entry in sorted(state.items()):
        status, whole = report.status(entry), entry.get('whole') or {}
        if status == 'not_installable':
            items.append((name in broken, f'{_status_html("not_installable")} {new if name in broken else ""}'
                                          f'<strong>{E(name)}</strong>: {E(entry.get("note") or "could not be installed")}'))
        elif status == 'failing':
            failed, fresh_whole = entry.get('failed') or [], name in diff.get('whole_could_to_cant', [])
            parts = [names(failed, newly.get(name, []))] if failed else []
            if whole.get('coverage') == NOT_INSTALLABLE:
                parts.append(f"{new if fresh_whole else ''}cannot be installed with all the addons "
                             f"({E(whole.get('note') or 'see the log')})")
            elif only := [t for t in whole.get('failed') or [] if t not in failed]:
                parts.append("with all the addons (whole): " + names(only, newly_whole.get(name, [])))
            items.append((bool(newly.get(name) or newly_whole.get(name) or fresh_whole),
                          f'{_status_html("failing")} <strong>{E(name)}</strong>: {"; ".join(parts)}'))
    down = '<span class="st critical"><b>▼</b>Coverage down</span>'
    for key, label in (('coverage', 'per module'), ('coverage_whole', 'whole')):
        was, now = (old_summary or {}).get(key), summary.get(key)
        if was is not None and now is not None and now < was - 0.05 and not diff.get('not_comparable'):
            items.append((True, f'{down} {new}in total, {label}: {was:.1f}% → {now:.1f}% '
                                f'(<span class="neg">{now - was:+.1f} pts</span>)'))
    for name, _, change, was, now in diff.get('metrics_changed', []):
        if change and change < 0:
            items.append((True, f'{down} {new}<strong>{E(name)}</strong>: {was}% → {now}% '
                                f'(<span class="neg">{change:+d} pts</span>)'))
    fresh_findings, gone_findings = findings
    if fresh_findings:
        items.append((True, f'<span class="st serious"><b>⚠</b>Security review</span> {new}<a href="#security">{plural(sum(fresh_findings.values()), "new security finding")} to '
                            'review</a>: ' + ", ".join(f"{E(title)} ({n})" for title, n in fresh_findings.items())))
    if survivors:
        items.append((True, f'<span class="st serious"><b>⚠</b>Mutation testing</span> {new}{plural(sum(survivors.values()), "new change")} no test notices: '
                            + ", ".join(f'<a href="#addon-{E(addon)}-mutation">{E(addon)}</a> ({n})'
                                        for addon, n in sorted(survivors.items()))))
    if scan and (made := [i for i in scan['items'] if i.get('new')]):
        items.append((True, f'<span class="st serious"><b>⚠</b>Database</span> {new}<a href="#dbonly">{plural(len(made), "new thing")} '
                            f'not in the code</a> in {E(scan["db"])} since its previous scan: '
                            + ", ".join(f"{E(i['kind'])} {E(i['name'])}" for i in made[:5]) + ("…" if len(made) > 5 else "")))
    for name, modules in diff.get('enterprise_added', []):
        items.append((True, f'<span class="st ent"><b>◆</b></span>{new}<strong>{E(name)}</strong> now depends on Odoo '
                            f'enterprise: {E(", ".join(modules))}'))
    for name in diff.get('added', []):
        if report.status(state.get(name, {})) == 'no_tests':
            items.append((True, f'{_status_html("no_tests")} {new}<strong>{E(name)}</strong>: a new addon without tests'))
    for module, result in sorted(((standard or {}).get('modules') or {}).items()):
        if result['failed']:
            items.append((False, f'{_status_html("failing")} <strong>{E(module)}</strong> (standard module, with your '
                                 f'addons): {names(result["failed"])}'))
    better = []
    if diff.get('fixed'):
        better.append(f"{plural(sum(len(t) for _, t in diff['fixed']), 'test')} fixed ({E(', '.join(n for n, _ in diff['fixed']))})")
    if diff.get('cant_to_could'):
        better.append("installable again: " + E(", ".join(diff['cant_to_could'])))
    if up := [(n, c) for n, _, c, *_ in diff.get('metrics_changed', []) if c and c > 0]:
        better.append("coverage up: " + ", ".join(f"{E(n)} +{c} pts" for n, c in up))
    if gone_findings:
        better.append(f"{plural(gone_findings, 'security finding')} gone")
    items.sort(key=lambda item: not item[0])  # what is new first
    fresh = sum(1 for is_new, _ in items if is_new)
    when = f"since the report of {E(since[:16].replace('T', ' '))}" if since and diff else ""
    told = ([f'<span class="neg">{fresh} new</span>'] if fresh else [f"nothing new"] if when else []) + (
        [f"{len(items) - fresh} still to fix"] if len(items) > fresh else [])
    body = (f'<ul>{"".join(f"<li>{html}</li>" for _, html in items)}</ul>' if items else
            '<p class="meta" style="margin:0">Nothing needs attention.</p>')
    if better:
        body += f'<p class="meta" style="margin:10px 0 0"><span class="pos">Better</span> {when}: {"; ".join(better)}.</p>'
    if stale_changes:  # the user's request 2026-12-06, like the security review; here since the mutation section left
        one = len(stale_changes) == 1
        body += (f'<p class="meta" style="margin:6px 0 0">{plural(len(stale_changes), "<code>[[mutation]]</code> line")} of '
                 f'<code>reviewed.toml</code> {"matches" if one else "match"} no change the tests miss anymore (the code '
                 f'changed or was removed, or a test notices it now), {"it" if one else "they"} can go: '
                 + ", ".join(f"<code>{E(i)}</code>" for i in stale_changes) + '</p>')
    return _section('attention', 'Needs attention', (" · ".join(told) or "nothing") + (f" ({when})" if when else ""), body)


def _standard(standard: Optional[dict]) -> str:
    """The tests of the standard modules, run with the custom addons installed (like odoo.sh)."""
    if not standard:
        return ""
    modules = standard.get('modules') or {}
    tests, failed = sum(r['tests'] for r in modules.values()), sum(len(r['failed']) for r in modules.values())
    when = E(standard.get('date', '')[:16].replace('T', ' '))
    failing = {module: r['failed'] for module, r in sorted(modules.items()) if r['failed']}
    summary = (f"{tests:,} {'test' if tests == 1 else 'tests'} in {plural(len(modules), 'standard module')}, "
               + (f'<span class="neg">{failed} failed</span>' if failed else "all passed") + f" ({when})")
    body = ('<p class="meta" style="margin:0 0 8px">Run with your addons installed, like odoo.sh '
            '(<code>jsa structure -c --standard-tests</code>).</p>'
            + ('<ul>' + "".join(f"<li><strong>{E(module)}</strong>: " + ", ".join(f"<code>{E(t)}</code>" for t in tests)
                                + "</li>" for module, tests in failing.items()) + '</ul>' if failing else ''))
    return _part('standard', 'Tests of the standard modules', summary, body)


def _detail(name: str, entry: dict, state: dict, used_by: list[str], enterprise: dict[str, list[str]],
            tools: str = "") -> str:
    """Everything about an addon, in its line of the table (the user, 2026-12-25: not spread over several sections):
    why it is not installable, its failed tests, the lines its tests do not cover, `tools` (its parts 'Mutation
    testing' and 'Security review'), the Odoo enterprise modules it needs, its dependencies."""
    parts = []
    if entry.get('older'):
        parts.append('<p class="meta" style="margin:0">≈ Its tests were run before a change in an addon it depends on: their '
                     'result and the coverage may no longer be exact. <code>jsa structure -c</code> runs them again.</p>')
    if entry.get('note'):
        parts.append(f"<h3>Why it is not installable</h3>{E(entry['note'])}")
    if entry.get('failed'):
        parts.append("<h3>Failed tests</h3><ul>" + "".join(f"<li><code>{E(t)}</code></li>" for t in entry['failed']) + "</ul>")
    if entry.get('skipped'):
        parts.append("<h3>Skipped tests</h3><ul>" + "".join(
            f"<li><code>{E(t)}</code>: {E(why)}</li>" for t, why in entry['skipped'].items()) + "</ul>")
    whole, failed = entry.get('whole') or {}, entry.get('failed') or []
    if whole.get('coverage') == NOT_INSTALLABLE and entry.get('coverage') != NOT_INSTALLABLE:
        parts.append(f"<h3>With all the addons (whole)</h3>Cannot be installed with them: {E(whole.get('note') or 'see the log')}")
    elif only := [t for t in whole.get('failed') or [] if t not in failed]:
        parts.append("<h3>Failing only with all the addons (whole)</h3><ul>"
                     + "".join(f"<li><code>{E(t)}</code></li>" for t in only) + "</ul>")
    if passing := [t for t in failed if 'failed' in whole and t not in whole['failed']]:
        parts.append("<h3>Passing with all the addons (whole)</h3>" + ", ".join(f"<code>{E(t)}</code>" for t in passing))
    if entry.get('files'):
        parts.append("<h3>Lines not covered by tests</h3><ul>" + "".join(
            f"<li><code>{E(f)}</code>: {E(lines)}</li>" for f, lines in sorted(entry['files'].items())) + "</ul>")
    parts.append(tools)
    if enterprise:
        parts.append("<h3>Odoo enterprise modules it needs</h3>" + ", ".join(
            f"{E(module)} ({'direct' if not via else 'through ' + E(', '.join(via))})" for module, via in enterprise.items()))
    custom = [d for d in entry.get('depends', []) if d in state]
    standard = [d for d in entry.get('depends', []) if d not in state]
    parts.append(f"<h3>Dependencies</h3>Custom: {E(', '.join(custom)) or 'none'}<br>Standard: {E(', '.join(standard)) or 'none'}"
                 f"<br>Used by: {E(', '.join(used_by)) or 'no other custom addon'}")
    return "".join(parts)


def _table(state: dict, enterprise: dict, reviewed: Optional[dict] = None, mutation: Optional[dict] = None,
           diff: Optional[dict] = None, security_before: Optional[dict] = None, reviewed_changes: Optional[dict] = None,
           outdated: Optional[dict] = None, coverage_outdated: list[str] = ()) -> str:
    """The addons, not folded (the user, 2026-11-26: Status, Tests and Failed in one column, Mutation next to Coverage,
    no Used by column); a click on a line shows everything about the addon (`_detail`). What changed since the report
    compared with: a new addon tagged, its coverage +/-, the tests failing since, the security findings new since.
    `mutation`: the results of jsa mutation on today's code, `outdated` those of addons whose code changed since
    (`coverage_outdated`: the same for the coverage),
    `reviewed_changes` the [[mutation]] ids of reviewed.toml. Each line is `#addon-<name>` (its parts
    `#addon-<name>-mutation`, `-security`): a link to it opens it."""
    diff, reviewed = diff or {}, reviewed or {}
    mutation, outdated, reviewed_changes = mutation or {}, outdated or {}, reviewed_changes or {}
    used_by = {name: sorted(n for n, e in state.items() if name in e.get('depends', [])) for name in state}
    open_ = lambda e: [f for f in e.get('security') or [] if f['id'] not in reviewed]
    to_review = {name: len(open_(e)) for name, e in state.items()}
    fresh = {name: sum(1 for f in open_(e) if security_before is not None and f['id'] not in security_before)
             for name, e in state.items()}
    scores = {name: (mutation_score(result), mutation_score_all(result)) for name, result in mutation.items()}
    survivors = {name: sum(1 for m in result.get('mutants', []) if m.get('status') == 'survived'
                           and m['id'] not in reviewed_changes) for name, result in mutation.items()}
    coverage_change = {name: change for name, _, change, *_ in diff.get('metrics_changed', []) if change}
    newly = {name: len(tests) for name, tests in diff.get('newly_failing', [])}
    columns = ([("name", "Addon", ""), ("coverage", "Coverage", "tight")]
               + ([("mutation", "Mutation", "tight")] if mutation or outdated else [])
               + [("tests", "Tests", "tight"), ("loc", "Lines of code", "num"), ("ent", "Enterprise", "num"),
                  ("security", "Security", "num")])
    head = "".join(f'<th data-key="{key}" class="{css}">{label}</th>' for key, label, css in columns)
    bodies = []
    for name, entry in sorted(state.items(), key=lambda item: (STATUS_RANK[report.status(item[1])], item[0])):
        state_name = report.status(entry)
        coverage = entry['coverage'] if isinstance(entry.get('coverage'), int) and entry['coverage'] >= 0 else -1
        failed = len(entry.get('failed') or [])
        ent = enterprise.get(name, {})
        reached, everything = scores.get(name, (None, None))
        if name in outdated:
            mutation_cell = ('<td class="tight" title="Its code changed since jsa mutation measured it: no score until '
                             'measured again"><span class="whole">out of date</span></td>')
        elif mutation or outdated:
            mutation_cell = (f'<td class="tight" title="Changes of its code noticed by the tests (jsa mutation): of those '
                             f'its tests reach, and of all">{"" if reached is None else f"{_older(mutation.get(name))}{reached}%"}'
                             + (f'<span class="whole">{everything}% of all</span>' if everything is not None else "")
                             + '</td>')
        else:
            mutation_cell = ""
        security_cell = (f'{to_review[name] or ""}' + (f' <span class="neg" title="New since the report compared with">'
                                                       f'+{fresh[name]}</span>' if fresh[name] else ''))
        new_tag = '<span class="tag">new</span>' if name in diff.get('added', []) else ''
        tools = (_addon_mutation(name, mutation.get(name), reviewed_changes, name in outdated)
                 + _addon_security(name, entry.get('security'), reviewed, security_before))
        bodies.append(
            f'<tbody class="addon" id="addon-{E(name)}" data-name="{E(name.lower())}" data-status="{state_name}" '
            f'data-coverage="{coverage}" data-mutation="{-1 if reached is None else reached}" '
            f'data-survivors="{survivors.get(name, 0)}" data-tests="{STATUS_RANK[state_name] * 10000 - failed}" '
            f'data-loc="{entry.get("loc", 0)}" data-ent="{len(ent)}" data-security="{to_review[name]}">'
            f'<tr><td class="name">{new_tag}{E(name)}</td><td class="tight">{_coverage_html(entry, coverage_change.get(name))}</td>'
            f'{mutation_cell}<td class="tight">{_tests_html(entry, newly.get(name, 0), name in coverage_outdated)}</td><td class="num">{entry.get("loc", 0):,}</td>'
            f'<td class="num" title="{E(", ".join(ent))}">{len(ent) or ""}</td>'
            f'<td class="num" title="Security findings to review">{security_cell}</td></tr>'
            f'<tr class="detail"><td colspan="{len(columns)}">{_detail(name, entry, state, used_by[name], ent, tools)}</td></tr></tbody>')
    options = "".join(f'<option value="{name}">{label}</option>' for name, (label, _, _) in STATUS.items())
    options += '<option value="enterprise">Needs Odoo enterprise</option>'
    if mutation:
        options += '<option value="survivors">Changes no test notices to review</option>'
    if any('security' in e for e in state.values()):
        options += '<option value="security">Security findings to review</option>'
    return (f'<section><h2>Addons ({len(state)})</h2><div class="controls">'
            '<input type="search" id="search" placeholder="Filter by name" aria-label="Filter addons by name">'
            f'<select id="only" aria-label="Filter the addons"><option value="">All addons</option>{options}</select>'
            '<span class="meta" style="margin:0">Click a line for everything about the addon, a column title to sort.</span></div>'
            f'<table id="addons"><thead><tr>{head}</tr></thead>{"".join(bodies)}</table></section>')


def _change(new: int, gone: int) -> str:
    """'+2 new, −1 gone' since the previous report ('' when nothing changed)."""
    parts = ([f'<span class="neg">+{new} new</span>'] if new else []) + ([f'<span class="pos">−{gone} gone</span>'] if gone else [])
    return ", ".join(parts)


def _security(state: dict, reviewed: dict, before: Optional[dict], off=()) -> str:
    """The security review, folded: one line per rule (what it looks for when clicked; how many findings to review
    and the change since the previous report, + new, − gone; how many reviewed; the addons holding them, a click opens
    the line of the addon, where its findings are: `_addon_security`), then the stale lines of reviewed.toml and the
    rules switched off in config.toml. `before`: {id: rule} of the previous report, None if it had no security review."""
    if not any('security' in e for e in state.values()):
        return ""
    findings = [f for e in state.values() for f in e.get('security') or []]
    current = {f['id'] for f in findings}
    is_new = lambda f: before is not None and f['id'] not in before
    stale = sorted(reviewed.keys() - current)
    link = lambda addon, n: f'<span class="nw"><a href="#addon-{E(addon)}-security">{E(addon)}</a> {n}</span>'
    rows, total, total_new, total_gone, total_done = [], 0, 0, 0, 0
    for r in security.RULES:
        if r.key in off:
            continue
        mine = [f for f in findings if f['rule'] == r.key]
        to_review = [f for f in mine if f['id'] not in reviewed]
        done = len(mine) - len(to_review)
        new = sum(1 for f in to_review if is_new(f))
        gone = sum(1 for i, rule in (before or {}).items() if rule == r.key and i not in current and i not in reviewed)
        total, total_new, total_gone, total_done = total + len(to_review), total_new + new, total_gone + gone, total_done + done
        change = _change(new, gone)
        doc = ("".join(f"<p>{E(' '.join(p.split()))}</p>" for p in r.text.split("\n\n"))
               + f'<p class="meta">Its key: <code>{r.key}</code>. To switch it off, in config.toml: '
                 f'<code>[security] skip = ["{r.key}"]</code></p>')
        where = sorted(Counter(f['addon'] for f in to_review).items())
        rows.append(f'<tr data-rule="{r.key}"{"" if to_review else " class=quiet"}><td><details class="rdoc" id="rule-{r.key}">'
                    f'<summary><strong>{E(r.title)}</strong> <span class="rkind">{E(r.kind)}</span></summary>{doc}</details></td>'
                    f'<td class="num">{len(to_review) or "–"}{f" ({change})" if change else ""}</td>'
                    f'<td class="num">{done or ""}</td><td>{", ".join(link(a, n) for a, n in where)}</td></tr>')
    body = ('<p class="meta" style="margin:0 0 10px">Places of your code to look at, found by reading the files: not '
            'proof of a flaw. Click a rule for what it looks for and what it leaves out, an addon for its findings (in '
            'its line of the table). When a finding is fine, copy its lines into <code>reviewed.toml</code> (next to '
            '<code>config.toml</code>; the button is under the finding) and say why in <code>reason</code>: it leaves '
            'the list and the chart.</p><table class="plain rules"><thead><tr><th>Rule</th><th class="num">To review</th>'
            f'<th class="num">Reviewed</th><th>In the addons</th></tr></thead><tbody>{"".join(rows)}</tbody></table>')
    if stale:
        one = len(stale) == 1
        body += (f'<p class="meta">{plural(len(stale), "line")} of <code>reviewed.toml</code> {"matches" if one else "match"} '
                 f'no finding anymore (the code changed or was removed), {"it" if one else "they"} can go: {", ".join(f"<code>{E(i)}</code>" for i in stale)}</p>')
    if off:
        body += ('<p class="meta">Switched off in config.toml (<code>[security] skip</code>): '
                 + ", ".join(f"<code>{E(key)}</code>" for key in off) + '</p>')
    change = _change(total_new, total_gone)
    return _part('security', 'Security review', (f"{total} to review" if total else "nothing to review")
                 + (f" ({change})" if change else "") + (f" · {total_done} reviewed" if total_done else ""), body)


def _addon_security(name: str, findings: Optional[list], reviewed: dict, before: Optional[dict]) -> str:
    """The part 'Security review' of an addon's line: its findings by rule (the new ones first, tagged), each with
    the lines to copy into reviewed.toml, a link to what its rule looks for (in the section Security review); those
    reviewed folded with their reason. Nothing when the review did not run (None) or found nothing."""
    if not findings:
        return ""
    is_new = lambda f: before is not None and f['id'] not in before
    place = lambda f: (f['file'], f['line'])

    def item(f: dict, reason: Optional[str] = None) -> str:
        where = f" · {E(f['where'])}" if f.get('where') else ""
        end = (f'<div class="why">Reviewed: {E(reason)}</div>' if reason is not None else
               f'<button class="copy" data-copy="{E(security.review_entry(f))}">Copy for reviewed.toml</button>')
        tag = '<span class="tag">new</span>' if reason is None and is_new(f) else ""
        return (f'<li class="finding">{tag}<code>{E(f["file"])}:{f["line"]}</code>{where}<div class="why">{E(f["why"])}</div>'
                f'<pre>{E(f["code"])}</pre>{end}</li>')

    groups, total, total_new = [], 0, 0
    for r in security.RULES:
        mine = sorted((f for f in findings if f['rule'] == r.key and f['id'] not in reviewed),
                      key=lambda f: (not is_new(f), *place(f)))
        if mine:
            total, total_new = total + len(mine), total_new + sum(1 for f in mine if is_new(f))
            groups.append(f'<p class="rulename">{E(r.title)} · <a href="#rule-{r.key}">what it looks for</a></p>'
                          f'<ul class="findings">{"".join(item(f) for f in mine)}</ul>')
    done = sorted((f for f in findings if f['id'] in reviewed), key=place)
    if done:
        groups.append(f'<details class="reviewed"><summary>Reviewed ({len(done)})</summary><ul class="findings">'
                      + "".join(item(f, reviewed[f['id']]) for f in done) + '</ul></details>')
    note = ((f"{total} to review" if total else "nothing to review")
            + (f' (<span class="neg">+{total_new} new</span>)' if total_new else "") + (f" · {len(done)} reviewed" if done else ""))
    return f'<h3 id="addon-{E(name)}-security">Security review <span class="hnote">{note}</span></h3>' + "".join(groups)


REMOVALS = mutants.REMOVALS


def mutation_counts(result: dict) -> dict:
    """How many changes of 'jsa mutation' the tests noticed (killed), did not (survived), never ran (not reached)."""
    statuses = [m.get('status') for m in result.get('mutants', [])]
    return {status: statuses.count(status) for status in ('killed', 'survived', 'not reached')}


def mutation_score(result: dict) -> Optional[int]:
    """Of the changes the tests reach, the share they notice (killed / (killed + survived)): how well they check what
    they run; None when none."""
    counts = mutation_counts(result)
    reached = counts['killed'] + counts['survived']
    return round(100 * counts['killed'] / reached) if reached else None


def mutation_score_all(result: dict) -> Optional[int]:
    """Of all the changes, the share the tests notice (killed / all): the changes in code no test runs count as not
    noticed (what PIT and Infection call the mutation score); None when none."""
    counts = mutation_counts(result)
    total = sum(counts.values())
    return round(100 * counts['killed'] / total) if total else None


def run_mutation(run: dict) -> Optional[tuple[float, Optional[float]]]:
    """The mutation scores of a recorded commit (jsa backfill --mutation), all its addons together: of all the changes,
    of those the tests reach. None when it has none, not all of it yet, or made by other rules (not comparable)."""
    measured = run.get('mutation') or {}
    if not measured.get('done') or measured.get('rules') != mutants.RULES_VERSION:
        return None
    count = lambda status: sum(entry.get(status, 0) for entry in measured['addons'].values())
    killed, reached = count('killed'), count('killed') + count('survived')
    total = reached + count('not reached')
    return (round(100 * killed / total, 1), round(100 * killed / reached, 1) if reached else None) if total else None


def _mutation_detail(run: dict) -> str:
    """'12 addons, 430 changes' (tooltip of a point of the mutation chart)."""
    addons = run['mutation']['addons'].values()
    failed = sum(1 for entry in addons if entry.get('failed'))
    changes = sum(entry.get(status, 0) for entry in addons for status in ('killed', 'survived', 'not reached'))
    return (f"{plural(len(addons) - failed, 'addon')}, {plural(changes, 'change')}"
            + (f" ({plural(failed, 'addon')} not measured)" if failed else ""))


def change_words(mutant: dict, code) -> str:
    """'move._post() is removed', its code written by `code` (HTML in the report, backticks in the terminal)."""
    short = lambda text: code(text if len(text) <= 160 else text[:159] + "…")
    if mutant.get('op') in REMOVALS:
        return f"{short(mutant['original'])} is removed"
    if mutant.get('op') == "empty return":  # mutants.emptied: no records, 0, []
        return f"{short(mutant['original'])} is returned {'as 0' if mutant['mutated'] == '0' else 'empty'}"
    return f"{short(mutant['original'])} becomes {short(mutant['mutated'])}"


def _change_html(mutant: dict) -> str:
    """'If <code>move._post()</code> is removed, no test fails.'"""
    return f"If {change_words(mutant, lambda text: f'<code>{E(text)}</code>')}, no test fails."


def mutation_entry(addon: str, mutant: dict) -> str:
    """The lines to copy into reviewed.toml for a change that cannot matter (ASCII: pasted in any editor)."""
    return (f"[[mutation]]\nid = \"{mutant['id']}\"  # {addon}/{mutant['file']}:{mutant['line']} | {mutant['function']} | "
            f"{mutant['op']}\nreason = \"\"\n")


def _addon_mutation(name: str, result: Optional[dict], reviewed: dict, outdated: bool = False) -> str:
    """The part 'Mutation testing' of an addon's line (the user, 2026-12-25: the section of jsa mutation removed):
    its two scores (of the changes its tests reach, of all its changes), the changes no test notices as sentences
    (those new since its previous run first, tagged) with the lines to copy into reviewed.toml, those reviewed folded,
    its scores run after run; how the scores are computed: a pop-up (`_how_dialog`, one for the page). An out-of-date
    result (its code changed since: the user, 2026-12-06, kept, not shown) is said. Nothing when jsa mutation never
    measured the addon."""
    how = '<button type="button" class="linky" data-dialog="how-mutation">how the scores are computed</button>'
    head = lambda note: f'<h3 id="addon-{E(name)}-mutation">Mutation testing <span class="hnote">{note} · {how}</span></h3>'
    if outdated:
        return head("out of date") + (
            '<p class="meta" style="margin:0">Its code changed since <code>jsa mutation</code> measured it: its result is '
            f'kept, not shown, shown again once measured again (<code>jsa mutation {E(name)}</code>) or when the code is '
            'back (the branch it was measured on).</p>')
    if result is None:
        return ""
    counts = mutation_counts(result)
    survivors = sorted((m for m in result.get('mutants', []) if m.get('status') == 'survived'),
                       key=lambda m: (not m.get('new'), m['file'], m['line']))
    to_review = [m for m in survivors if m['id'] not in reviewed]
    done = [m for m in survivors if m['id'] in reviewed]
    when = E(str(result.get('date', ''))[:16].replace('T', ' '))
    notes = (['≈ Measured before a change in an addon it depends on: may no longer be exact. '
              f'<code>jsa mutation {E(name)}</code> measures it again.'] if result.get('older') else [])
    for why in sorted(set(result.get('skipped', {}).values())):
        tests = [t for t, reason in result['skipped'].items() if reason == why]
        notes.append(f"{plural(len(tests), 'test')} skipped ({E(why)}), what only they check counts as not noticed: "
                     + ", ".join(f"<code>{E(t)}</code>" for t in tests))
    if result.get('browser_tests'):  # measured by jsa 0.54 or older
        notes.append(f"{plural(result['browser_tests'], 'browser test')} (tours) not run: what only they check counts as not "
                     "noticed")
    if result.get('left_out'):
        notes.append("left out, failing or flaky without any change: " + ", ".join(f"<code>{E(t)}</code>"
                                                                                   for t in result['left_out']))

    def item(m: dict, reason: Optional[str] = None) -> str:
        end = (f'<div class="why">Reviewed: {E(reason)}</div>' if reason is not None else
               f'<button class="copy" data-copy="{E(mutation_entry(name, m))}">Copy for reviewed.toml</button>')
        again = ' · checked by a real install (its code also runs while installing)' if m.get('checked') else ''
        tag = '<span class="tag">new</span>' if m.get('new') and reason is None else ''
        return (f'<li class="finding">{tag}<strong>{E(m["function"])}</strong> · <code>{E(m["file"])}:{m["line"]}</code>'
                f'{again}<div>{_change_html(m)}</div>{end}</li>')

    body = (f'<p class="meta" style="margin:0 0 6px">{plural(counts["killed"], "change")} noticed by the tests, '
            f'{counts["survived"]} not noticed, {counts["not reached"]} not reached by any test (the coverage shows '
            f'those) · {plural(result.get("tests", 0), "test")} · measured {when}'
            + (f' with Odoo {result["odoo"]}' if result.get('odoo') else '')
            + (f' in {_seconds(result["seconds"])}' if result.get('seconds') else '') + '</p>'
            + "".join(f'<p class="meta" style="margin:0 0 6px">{note}</p>' for note in notes))
    body += (f'<ul class="findings">{"".join(item(m) for m in to_review)}</ul>' if to_review else
             '<p class="meta">Nothing to change in its code: jsa only changes the code inside functions.</p>'
             if not result.get('mutants') else
             '<p class="meta">Every change the tests reach is noticed.</p>' if not done else '')
    if done:
        body += (f'<details class="reviewed"><summary>Reviewed ({len(done)})</summary><ul class="findings">'
                 + "".join(item(m, reviewed[m['id']]) for m in done) + '</ul></details>')
    runs = [(str(r.get('date', ''))[:16].replace('T', ' '),
             (round(100 * r['killed'] / (r['killed'] + r['survived'])),
              round(100 * r['killed'] / (r['killed'] + r['survived'] + r.get('not reached', 0)))))
            for r in result.get('runs', []) if r.get('killed', 0) + r.get('survived', 0)]
    if len(runs) >= 2:
        names = ("of the changes reached", "of all the changes")
        body += ('<p class="meta" style="margin:12px 0 0">Its scores, run after run '
                 '<span class="lines">' + "".join(f'<span><i{" class=" + chr(34) + "l1" + chr(34) if n else ""}></i>'
                                                  f'{label}</span>' for n, label in enumerate(names)) + '</span></p>'
                 + line_chart(f"Scores of {name}", runs, "%", 100, True, names=names))
    fresh = sum(1 for m in to_review if m.get('new'))
    score = lambda value: "–" if value is None else f"{value}%"
    note = ((f"{score(mutation_score(result))} of the changes reached · {score(mutation_score_all(result))} of all · "
             + (f"{len(to_review)} not noticed" if to_review else "nothing to review")
             + (f' (<span class="neg">+{fresh} new</span>)' if fresh else "") + (f" · {len(done)} reviewed" if done else ""))
            if result.get('mutants') else "nothing to change")
    return head(note) + body


def _how_dialog() -> str:
    """How the mutation scores are computed and how the changes are made: one pop-up for the page (the user,
    2026-12-25: essential, but not worth a section), opened from the line of any addon measured by jsa mutation."""
    return ('<dialog id="how-mutation"><form method="dialog"><button class="close" aria-label="Close">×</button></form>'
            '<h2>Mutation testing: how the scores are computed</h2>' + MUTATION_SCORES + _how_mutants() + '</dialog>')


# the two scores of an addon (the user, 2026-11-27: their formulas, not what mutation testing is)
MUTATION_SCORES = (
    '<div class="scores"><p>Each change of an addon\'s code is <strong>noticed</strong> (a test fails, or the code '
    'crashes or hangs), <strong>not noticed</strong> (its tests pass) or <strong>not reached</strong> (no test runs that '
    'code). A reviewed change still counts as not noticed.</p><ul>'
    '<li><strong>of the changes reached</strong> = noticed ÷ (noticed + not noticed)</li>'
    '<li><strong>of all the changes</strong> = noticed ÷ (noticed + not noticed + not reached)</li></ul></div>')


def _code_spans(text: str) -> str:
    """Text whose `code` is between backticks, as HTML."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", E(text))


def _how_mutants() -> str:
    """How the changes are made, folded: the rules of mutants.py (what becomes what), then what is left alone."""
    rows = "".join(f'<tr><td>{E(name)}</td><td>{_code_spans(what)}</td><td>{_code_spans(example)}</td></tr>'
                   for name, what, example in mutants.RULES)
    return ('<details class="how"><summary>How the changes are made</summary><table class="plain">'
            '<thead><tr><th>Rule</th><th>What changes</th><th>Example</th></tr></thead>'
            f'<tbody>{rows}</tbody></table><p>{_code_spans(mutants.LEFT_ALONE)}</p></details>')


# ---------- jsa structure -d: the database (the user's request 2026-12-08; mock-up agreed the same day) ----------

DB_CSS = static("database.css")

# the explorer of the groups: a model, a user, a group clicked (again: let go); wrapped in a function, the report's
# own script already has its names (D...)
DB_JS = static("database.js")


def _db_when(scan: dict) -> str:
    return E(str(scan.get('date', ''))[:16].replace('T', ' '))


def _db_not_in_code(scan: dict) -> str:
    """What the database holds that the code does not, by category (most to look at first), new since its previous
    scan tagged and first."""
    items, db = scan['items'], E(scan['db'])
    folds = []
    for key, title, why in database.CATEGORIES:
        mine = sorted((i for i in items if i['category'] == key), key=lambda i: (not i.get('new'), i['kind'], i['name']))
        if not mine:
            continue
        news = sum(1 for i in mine if i.get('new'))
        edited, modules, changed = key in ('edited', 'changed'), key == 'modules', key == 'changed'
        head = ('<th>Kind</th><th>Name</th>' + ('' if changed else '<th>Model</th>') + ('' if modules else '<th>XML id</th>')
                + ('<th>What differs</th>' if changed else '')
                + ('' if modules else f'<th>{"Last change" if edited else "Created"}</th>') + ('<th>At the next update</th>' if edited else ''))
        rows = "".join(
            f'<tr><td>{E(i["kind"])}</td><td>{"<span class=tag>new</span>" if i.get("new") else ""}<b>{E(i["name"])}</b>'
            + (f'<pre>{E(i["code"])}</pre>' if i.get('code') else '') + '</td>'
            + ('' if changed else '<td>' + (f'<code>{E(i["about"])}</code>' if i["about"] else '') + '</td>')
            + ('' if modules else f'<td class="src">{E(i["xml"] or "none (made by hand)")}</td>')
            + (f'<td>{E(i.get("what", ""))}</td>' if changed else '')
            + ('' if modules else f'<td class="src">{E(i["when"])}</td>')
            + (f'<td class="src">{E(i.get("update", ""))}</td>' if edited else '') + '</tr>' for i in mine)
        folds.append(f'<details class="rule dbkind {key}"><summary><span class="rname">{E(title)}</span><span class="rkind">'
                     f'{len(mine)}' + (f' (<span class="neg">+{news} new</span>)' if news else '') + '</span>'
                     '<span class="rcount"></span></summary>' + (f'<div class="why2">{E(why)}</div>' if why else '')
                     + (f'<div class="why2">Compared on {E(str(scan["compared"])[:16].replace("T", " "))}.</div>'
                        if changed and scan.get('compared') else '')
                     + f'<table class="items plain"><tr>{head}</tr>{rows}</table></details>')
    new = sum(1 for i in items if i.get('new'))
    code = sum(1 for i in items if i['category'] == 'code')
    studio = sum(1 for i in items if i['category'] == 'studio')
    differ = sum(1 for i in items if i['category'] == 'changed')
    summary = (f"{plural(len(items) - differ, 'thing')} not in the code" if len(items) > differ else "everything comes from the code") + (
        f' (<span class="neg">+{new} new</span> since its previous scan)' if new else "") + (
        f" · {code} holding Python code" if code else "") + (f" · {studio} made with Studio" if studio else "") + (
        " · " + plural(differ, "record of the modules differs", "records of the modules differ") + " from the code" if differ else "")
    intro = (f'<p class="meta" style="margin:0 0 10px">Database <b>{db}</b>, scanned {_db_when(scan)}'
             + (f' (Odoo {E(str(scan["odoo"]))})' if scan.get('odoo') else '')
             + ': the records no addon defines (no XML id, or one of <code>__export__</code>, <code>__import__</code>, '
               '<code>studio_customization</code>), the views of the modules edited by hand'
             + (', the records of the modules that differ from the code' if scan.get('compared') else '')
             + ', the modules out of step with the code' + (f' and the addons paths of the profile <b>{E(str(scan["profile"]))}</b>' if scan.get('profile') else '')
             + '. Left out, Odoo makes them itself: the website pages and their edits, the fields of the analytic plans. '
               '<code>jsa structure -d &lt;db&gt;</code> scans a database again, with <code>--compare</code> also '
               'compares its records with a fresh install of the code (minutes).</p>')
    return _part('dbonly', f'Database {scan["db"]}: what is not in the code', summary, intro + "".join(folds))


def _db_enterprise(scan: dict) -> str:
    ent, db = scan['enterprise'], E(scan['db'])
    count = sum(len(v) for v in ent.values())
    if not count:
        return _part('dbent', f'Database {scan["db"]}: Odoo enterprise', "no enterprise module installed",
                     f'<p class="meta">No Odoo enterprise module (license OEEL-1) is installed in <b>{db}</b>.</p>')
    needed = "".join(f'<tr><td><code>{E(m)}</code></td><td>{E(", ".join(by))}</td></tr>' for m, by in ent['needed'])
    names = lambda modules: ", ".join(f"<code>{E(m)}</code>" for m in modules)
    body = (f'<p class="meta" style="margin:0 0 10px">The Odoo enterprise modules installed in <b>{db}</b> (license '
            f'OEEL-1), and the modules of the database that need them (what <code>jsa enterprise {db}</code> says).</p>'
            + (f'<h3 style="font-size:15px;margin:0 0 4px">Needed by modules that are not enterprise ({len(ent["needed"])})</h3>'
               f'<table class="items plain" style="margin-left:0;width:100%"><tr><th>Enterprise module</th><th>Needed by</th></tr>'
               f'{needed}</table>' if ent['needed'] else '<p>None of them is needed by a module that is not enterprise.</p>')
            + (f'<p><b>Applications used by people</b> ({len(ent["apps"])}): {names(ent["apps"])}</p>' if ent['apps'] else '')
            + (f'<p><b>Other enterprise modules</b> ({len(ent["others"])}): {names(ent["others"])}</p>' if ent['others'] else ''))
    return _part('dbent', f'Database {scan["db"]}: Odoo enterprise',
                 f"{plural(count, 'enterprise module')} installed · {len(ent['needed'])} needed by modules that are not enterprise", body)


# what can look wrong in the groups, in this order: {kind: (label, one, several)}
GROUP_KINDS = {
    "risk": ("Risk", "group implies an administrator group", "groups imply an administrator group"),
    "noeffect": ("No effect", "record rule never restricts anything", "record rules never restrict anything"),
    "dup": ("Duplicate", "link is a duplicate", "links are duplicates"),
    "nobody": ("Nobody has it", "group nobody has, still used", "groups nobody has, still used: removing one would break what uses it"),
    "unused": ("Unused", "", ""),
    "db": ("Not in code", "", ""),
}


def _group_finding(found: list, groups: dict) -> str:
    """One finding of the groups (database.findings), as a sentence."""
    n = lambda k: f"<b>{E(groups[k][0])}</b>"
    kind = found[0]
    if kind == "risk":
        can = "change every setting, users and access rights included" if found[2] == "base.group_system" else "manage users and access rights"
        today = plural(found[3], "user") + " today" if found[3] else "nobody has it today"
        text = f"{n(found[1])} implies {n(found[2])}: whoever is given it can {can} ({today})."
    elif kind == "dup":
        text = f"{n(found[1])} → {n(found[2])} is a duplicate link: it already comes through {n(found[3])}."
    elif kind == "noeffect":
        _, rule, model, group, through = found
        also = "also has" if group == through else f"also gets {n(through)}, which has"
        text = (f"The record rule <b>{E(rule)}</b> never restricts anything on <code>{E(model)}</code>: {n(group)} {also} "
                f"a rule letting every record through (one of a user's group rules is enough for Odoo).")
    elif kind == "nobody":
        text = f"{n(found[1])}: {E(', '.join(found[2]))}."
    else:
        text = (plural(len(found[1]), "group exists", "groups exist") + " only in the database (made by hand or exported, "
                "not in any addon): " + ", ".join(E(groups[k][0]) for k in found[1]) + ".")
    return text


def _group_findings(findings: list[list], groups: dict) -> str:
    """What looks wrong in the groups, by kind (the user, 2026-12-20): a kind found several times is folded under its
    count, the unused groups are on one line, so that the explorer below stays near."""
    lines = []
    for kind, (label, one, many) in GROUP_KINDS.items():
        mine = [f for f in findings if f[0] == kind]
        tag = f'<span class="k {kind}">{label}</span>'
        if not mine:
            continue
        if kind == "unused":
            lines.append(f'<li>{tag}{", ".join("<b>" + E(groups[f[1]][0]) + "</b>" for f in mine)}: nobody has '
                         f'{"it" if len(mine) == 1 else "them"}, and nothing was found using {"it" if len(mine) == 1 else "them"} '
                         '(access rights, rules, menus, views, actions, other groups, the code of your addons).</li>')
        elif len(mine) == 1:
            lines.append(f'<li>{tag}{_group_finding(mine[0], groups)}</li>')
        else:
            lines.append(f'<li><details class="gkind {kind}"><summary>{tag}{plural(len(mine), one, many)}</summary><ul>'
                         + "".join(f"<li>{_group_finding(f, groups)}</li>" for f in mine) + '</ul></details></li>')
    return "".join(lines)


def _db_groups(scan: dict, svg: Optional[str]) -> str:
    """The groups and access rights of the database: what looks wrong, then the explorer (a model, a user, a group)."""
    data = scan['groups']
    groups, users = data['groups'], data['users']
    checked = 'uses' in data  # a scan of jsa 0.50 or older called unused groups that a view or the code uses
    found = [f for f in data['findings'] if checked or f[0] != "unused"]
    finds = _group_findings(found, groups)
    if not checked:
        finds += (f'<li><span class="k unused">Unused</span>not said: scan this database again '
                  f'(<code>jsa structure -d {E(scan["db"])}</code>), jsa now checks what uses a group.</li>')
    models = sorted({a[0] for a in data['access']})
    payload = {**{k: data[k] for k in ('groups', 'users', 'access', 'rules', 'menus')}, 'models': models}
    graph = (f'<div><div class="gbox">{svg}</div><div class="legend2">'
             '<span><i style="background:#dbe8fb;border-color:#2f6fce"></i>your addons</span>'
             '<span><i style="background:#fde4cc;border-color:#c2610c;border-style:dashed"></i>only in the database</span>'
             '<span><i style="background:#f0efec;border-color:#c3c2b7"></i>standard (only those linked to the others)</span>'
             '<span>A → B: A implies B (its users get B)</span><span style="color:#b3261e">red: implies an administrator group</span>'
             '<span style="color:#8a6d00">dashed: duplicate link</span></div></div>') if svg else ""
    none = ('' if svg else '<p class="meta">No group of your addons nor made in the database: no graph. The search '
                           'covers every group.</p>')
    body = (f'<div class="explorer">' + (f'<ul class="gfind">{finds}</ul>' if finds else '<p class="meta">Nothing looks wrong in the groups.</p>')
            + none + '<div class="bar">'
            '<label>Model <input type="search" id="gmodel" list="gmodels" placeholder="e.g. sale.order" autocomplete="off"></label>'
            '<label>User <input type="search" id="guser" list="gusers" placeholder="a name" autocomplete="off"></label>'
            '<button type="button" id="gclear">Clear</button>'
            '<label><input type="checkbox" id="gzoom" checked> Zoom on the selection</label>'
            '<span class="meta" style="margin:0">or click a group (again to let it go)</span></div>'
            f'<datalist id="gmodels">{"".join(f"<option value={chr(34)}{E(m)}{chr(34)}>" for m in models)}</datalist>'
            f'<datalist id="gusers">{"".join(f"<option value={chr(34)}{E(u[0])}{chr(34)}>" for u in users.values())}</datalist>'
            f'<div class="split{"" if svg else " alone"}">{graph}<div class="panel" id="gpanel"></div></div>'
            f'<script type="application/json" id="gdata">{json.dumps(payload).replace("</", "<" + chr(92) + "/")}</script></div>')
    mine = sum(1 for g in groups.values() if g[1] == "code")
    made = sum(1 for g in groups.values() if g[1] == "db")
    summary = (f"{plural(len(groups), 'group')} ({mine} of your addons, {made} only in the database) · "
               + plural(len(users), "internal user") + (f" · {plural(len(found), 'thing')} to look at" if found else ""))
    return _part('dbgroups', f'Database {scan["db"]}: groups and access', summary,
                 f'<p class="meta" style="margin:0 0 10px">Scanned {_db_when(scan)}: the active internal users.</p>' + body)


def _database(scan: Optional[dict], svg: Optional[str]) -> str:
    return (_db_not_in_code(scan) + _db_enterprise(scan) + _db_groups(scan, svg)) if scan else ""



def _seconds(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m{seconds % 60:02d}s"


def _graph(graphs: dict, mutation: bool = False, older: bool = False) -> str:
    """mutation: results of jsa mutation exist: the addons can be colored by their mutation score instead of their
    coverage (the user's request 2026-11-27: the same colors, of all the changes; the coverage stays the default).
    older: some addons were measured before a change in one they depend on."""
    if not graphs.get('custom'):
        return ('<section><h2>Dependency graph</h2><span class="meta">Not drawn: graphviz is not installed '
                '(<code>sudo apt install graphviz</code>, then run the command again).</span></section>')
    return ('<section><h2>Dependency graph</h2><div class="controls">'
            '<label><input type="checkbox" id="std"> Show standard modules</label>'
            '<label title="A link A → C is a duplicate when the graph already shows another path, e.g. A → B → C">'
            '<input type="checkbox" id="dup"> Show duplicate links<span id="dupcount"></span></label>'
            + ('<label>Color by <select id="colorby"><option value="color" data-name="Coverage" data-none="not measured, or out of date">'
               'coverage</option><option value="mutation" data-name="Mutation score (of all the changes)" '
               'data-none="no score: not run by jsa mutation, out of date, or nothing to change">mutation score</option></select></label>' if mutation else '') +
            '<input type="search" id="gsearch" placeholder="Find an addon" aria-label="Find an addon in the graph">'
            '<button data-zoom="0.8" aria-label="Zoom out">−</button><button data-zoom="1.25" aria-label="Zoom in">+</button>'
            '<button data-zoom="0">Fit</button><button id="download">Download image</button>'
            '<span class="meta" style="margin:0">An arrow goes from an addon to what it depends on. Click an addon to isolate its links.</span></div>'
            + "".join(f'<div class="depgraph" id="graph-{key.replace("_", "-")}">{graphs.get(key) or ""}</div>'
                      for key in ('custom', 'all', 'custom_dup', 'all_dup')) +
            '<div class="legend"><span><span id="colorname">Coverage</span> 0%<span class="grad"></span>100%</span>'
            '<span><i style="background:#fcfcfb;border-style:dashed"></i><span id="colornone">not measured, or out of date</span></span>'
            '<span><i style="background:#fcfcfb;border:3px solid #d03b3b"></i>✖ not installable</span>'
            '<span><i class="dot">!</i>failing tests</span>'
            + ('<span><i class="dot old">≈</i>measured before a change in an addon it depends on: may no longer be exact</span>'
               if older else '') +
            '<span><i style="background:#f0efec;border-radius:2px;border-color:#c3c2b7"></i>standard module</span>'
            '<span><i style="background:#ebe9f8;border-radius:2px;border:2px solid #4a3aa7"></i>◆ Odoo enterprise module</span>'
            '<span>Size of an addon: its lines of code</span>'
            '<span>⋯ duplicate link: A → C while A → B → C already shows it (hidden unless asked)</span></div></section>')


def number(value: float) -> str:
    """12,480 / 70.4: a value as shown in a label."""
    return f"{int(value):,}" if value == int(value) else f"{value:,.1f}"


def axis_number(value: float) -> str:
    """12.5k: short, for the axis."""
    return f"{value / 1000:,.4g}k" if abs(value) >= 10000 else f"{value:,.6g}"


def zoomed_axis(values: list[float], whole: bool = False) -> tuple[float, float, float]:
    """(low, high, step) of an axis covering the values with round ticks, instead of starting at 0. `whole`: counts,
    whose ticks are whole numbers (no "0.5 findings" when they are all 0)."""
    low, high = min(values), max(values)
    span = (high - low) or max(abs(high) * 0.02, 1)  # a flat line: a narrow band around it
    magnitude = 10 ** math.floor(math.log10(span / 2))
    if whole:
        magnitude = max(1, magnitude)
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10)
                if m * magnitude >= span / 2 and (not whole or float(m * magnitude).is_integer()))
    low, high = math.floor(low / step) * step, math.ceil(high / step) * step
    return low, (high if high > low else low + step), step


LINES = ("per module", "whole")  # the two lines of a chart measured both ways
MUTATION_LINES = ("of all the changes", "of those the tests reach")  # those of the mutation score


def line_chart(title: str, points: list[tuple], unit: str = "", y_max: Optional[float] = None,
               zoom: bool = False, events: list[tuple[float, str]] = (), css: str = "", names: tuple = (),
               xs: Optional[list[float]] = None, dates: list[tuple[float, str]] = ()) -> str:
    """Line chart of a measure over the runs (the section around it names it). points: (label, value[, tooltip]).
    With `names`, several lines: the value of a point is then a tuple, one value per line (None: that run did not
    measure it, the line goes straight to its next point); the second line is dashed (the legend is the section's).
    Each point has a tooltip (its label unless given), the first and last labels are on the x axis, the last
    value of each line is labeled. zoom: the axis covers the values instead of starting at 0 (+2% on 80,000 lines of
    code would look flat). events: (position on the x axis, counted in runs; what happened), drawn as dashed vertical
    lines. As wide as the page's sections (1200 = their width on a large screen: the text keeps its size there).
    css: more classes of the <svg>. xs: where each point is, counted in runs like the events (at scale: its date; by
    default one step per point); dates: (position, label) written on the x axis between the first and the last."""
    width, height, left, right, top, bottom = 1200, 200, 48, 72, 26, 24
    lines = [[p[1][n] for p in points] for n in range(len(names))] if names else [[p[1] for p in points]]
    values = [v for line in lines for v in line if v is not None]
    if zoom:
        low, high, step = zoomed_axis(values, whole=not unit)  # no unit: a count
        ticks = [low + i * step for i in range(round((high - low) / step) + 1)]
    else:
        low, high = 0, y_max or max(1, *values)
        ticks = [0, high / 2, high] if unit or high % 2 == 0 else [0, high]  # no half tick for counts
    at = lambda position: left + position * (width - left - right) / max(len(points) - 1, 1)
    x = lambda i: at(xs[i] if xs else i)
    y = lambda v: top + (1 - (v - low) / (high - low)) * (height - top - bottom)
    out = [f'<svg class="chart{" " + css if css else ""}" viewBox="0 0 {width} {height}" width="{width}" role="img" '
           f'aria-label="{E(title)}">']
    for tick in ticks:
        css = "axisline" if tick == ticks[0] else "gridline"
        out.append(f'<line class="{css}" x1="{left}" x2="{width - right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
                   f'<text x="{left - 6}" y="{y(tick) + 4:.1f}" text-anchor="end">{axis_number(tick)}{unit}</text>')
    for position, label in dates:
        out.append(f'<text class="date" x="{at(position):.1f}" y="{height - 6}" text-anchor="middle">{E(label)}</text>')
    for position, text in events:
        if 0 <= position <= len(points) - 1:
            here, near_end = at(position), at(position) > left + 0.7 * (width - left - right)
            short = text if len(text) <= 40 else text[:39] + "…"
            out.append(f'<g class="event"><title>{E(text)}</title><line x1="{here:.1f}" x2="{here:.1f}" y1="{top - 6}" '
                       f'y2="{height - bottom}"/><text x="{here + (-5 if near_end else 5):.1f}" y="{top - 9}" '
                       f'text-anchor="{"end" if near_end else "start"}">{E(short)}</text></g>')
    lasts = []  # (line, x, y, text) of the last value of each line
    for n, line in enumerate(lines):
        drawn = [(i, v) for i, v in enumerate(line) if v is not None]
        if drawn:
            out.append(f'<polyline{f" class={chr(34)}l{n}{chr(34)}" if n else ""} points="'
                       + " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in drawn) + '"/>')
            lasts.append([n, x(drawn[-1][0]) + 9, y(drawn[-1][1]) + 4, f"{number(drawn[-1][1])}{unit}"])
    for i, (label, _, *tooltip) in enumerate(points):
        shown = [(names[n] + " " if names else "", line[i]) for n, line in enumerate(lines) if line[i] is not None]
        tip = (f"<title>{E(tooltip[0] if tooltip else label)}: "
               + ", ".join(f"{E(name)}{number(v)}{unit}" for name, v in shown) + "</title>")
        for n, line in enumerate(lines):
            if line[i] is not None:
                out.append(f'<circle class="hit" cx="{x(i):.1f}" cy="{y(line[i]):.1f}" r="12">{tip}</circle>'
                           f'<circle class="dot{f" l{n}" if n else ""}" cx="{x(i):.1f}" cy="{y(line[i]):.1f}" r="4">{tip}</circle>')
    if len(lasts) == 2 and abs(lasts[0][2] - lasts[1][2]) < 13:  # labels apart
        middle = (lasts[0][2] + lasts[1][2]) / 2
        upper, lower = sorted(lasts, key=lambda last: last[2])
        upper[2], lower[2] = middle - 7, middle + 7
    for n, at_x, at_y, text in lasts:
        out.append(f'<text class="last{f" l{n}" if n else ""}" x="{at_x:.1f}" y="{at_y:.1f}">{text}</text>')
    out.append(f'<text x="{left}" y="{height - 6}">{E(points[0][0])}</text>')
    if len(points) > 1:
        out.append(f'<text x="{width - right}" y="{height - 6}" text-anchor="end">{E(points[-1][0])}</text>')
    return "".join(out) + '</svg>'


# the charts of the trend, in their default order: (key in the history = name in config.toml, title, unit, measured
# both ways: a second line, whole, from '<key>_whole'). Each one is zoomed on its values at first (80% -> 82% must
# show), its axis from 0 one click away (the user, 2026-11-24)
TREND_CHARTS = (
    ('coverage', "Coverage", "%", True),
    ('mutation', "Mutation score", "%", False),
    ('loc', "Lines of code", "", False),
    ('tests', "Tests", "", False),
    ('failed', "Failed tests", "", True),
    ('security', "Security findings to review", "", False),
    ('not_installable', "Not installable addons", "", True),
    ('no_tests', "Addons without tests", "", False),
    ('addons', "Addons", "", False),
    ('enterprise', "Enterprise dependencies", "", False),
)
TRENDS_OPEN = ('coverage', 'mutation', 'loc')  # unfolded at first, unless [report] trends_open of config.toml says otherwise


def code_date(run: dict):
    """When the measured code was written: the date of its last commit (recorded by the runs since 2026-11-21), else
    the date of the run. Measuring old commits places them in the past."""
    return report.parse_date(run.get('code_date') or run.get('date'))


def event_positions(dates: list, events: list[dict]) -> list[tuple[float, str]]:
    """Where each event falls on an x axis with one step per run: between the two runs around its date."""
    found = []
    for event in events:
        when = report.parse_date(event['date'])
        for i in range(len(dates) - 1):
            if dates[i] <= when <= dates[i + 1]:
                span = (dates[i + 1] - dates[i]).total_seconds()
                found.append((i + ((when - dates[i]).total_seconds() / span if span else 0), str(event['event'])))
                break
    return found


def _trend_section(key: str, title: str, unit: str, is_open: bool, runs: list[dict], events: list[dict],
                   value_of, custom: bool = False, detail=None, names: tuple = (), later: str = "counted on the recorded commits by the next jsa backfill") -> str:
    """One chart in its foldable section, titled with its last value. The runs are in the order of their code_date.
    Drawn twice: zoomed on its values (shown) and from 0 (class 'full'), a button swaps them (class 'from0' on the
    section, see JS). custom: a chart said to come later when no run recorded it yet (a measure of config.toml, the
    security review; the other charts are left out). detail: more about a run for the tooltip of its point.
    names: the lines of a chart measured both ways (LINES): value_of gives a tuple, one value per line."""
    has = (lambda v: any(x is not None for x in v)) if names else (lambda v: v is not None)
    points = [(r, value_of(r)) for r in runs if has(value_of(r))]
    head = f'<details class="trend" data-chart="{key}"{" open" if is_open else ""}><summary><span class="tname">{E(title)}</span>'
    if not points:
        return (head + '<span class="tnow">–</span><span class="tnote">'
                       f'{later}</span></summary></details>') if custom else ""
    label = lambda r: str(r.get('code_date') or r.get('date', ''))[:16].replace('T', ' ')
    if names:  # the last value of each line: per module in the title, whole next to it
        last = [next((v[n] for _, v in reversed(points) if v[n] is not None), None) for n in range(len(names))]
        head += (f'<span class="tnow">{"–" if last[0] is None else f"{number(last[0])}{unit}"}</span>'
                 + "".join(f'<span class="tnote">{E(name)} {number(v)}{unit}</span>'
                           for name, v in zip(names[1:], last[1:]) if v is not None))
    else:
        head += f'<span class="tnow">{number(points[-1][1])}{unit}</span>'
    if len(points) == 1:
        return head + f'<span class="tnote">one commit recorded so far ({E(label(points[0][0]))})</span></summary></details>'
    # the tooltip gives the Odoo version, and both dates for a run measured after its code was written (an old commit)
    tip = lambda r: label(r) + (f" · {r['commit'][:9]}" if r.get('commit') else "") + (f" · Odoo {r['odoo']}" if r.get('odoo') else "") + (
        f" (measured {str(r['date'])[:10]})" if r.get('code_date') and r.get('date') and str(r['code_date'])[:10] != str(r['date'])[:10] else "") + (
        f" · {detail(r)}" if detail and detail(r) else "")
    dates = [code_date(r) for r, _ in points]
    happened = list(events) + version_changes([r for r, _ in points])
    span = (dates[-1] - dates[0]).total_seconds() if all(dates) else 0
    if span:  # at scale (the user, 2026-11-27): each commit at its date, counted in runs like the events
        place = lambda when: (when - dates[0]).total_seconds() / span * (len(points) - 1)
        xs = [place(when) for when in dates]
        marks = [(place(when), str(e['event'])) for e in happened
                 if (when := report.parse_date(e['date'])) and dates[0] <= when <= dates[-1]]
        quarters = [dates[0] + (dates[-1] - dates[0]) * k / 4 for k in (1, 2, 3)]
        # written when 4 days or more apart: a day between each, no date twice nor the one of the first or last point
        ticks = [(place(when), when.strftime('%Y-%m-%d')) for when in quarters] if span >= 4 * 86400 else []
    else:  # no dates, or all the same: one step per commit
        xs, ticks = None, []
        marks = event_positions(dates, happened) if all(dates) else []
    chart = lambda zoom: line_chart(title, [(label(r), v, tip(r)) for r, v in points], unit, 100 if unit == "%" else None,
                                    zoom, marks, "zoomed" if zoom else "full", names, xs, ticks)
    legend = ('<span class="lines">' + "".join(f'<span><i{f" class={chr(34)}l{n}{chr(34)}" if n else ""}></i>{E(name)}</span>'
                                               for n, name in enumerate(names)) + '</span>') if names else ""
    return (head + f'</summary><div class="axisbar">{legend}<button type="button" class="axis" title="The axis of this chart '
            'starts at 0, or covers only its values">Axis from 0</button></div>' + chart(True) + chart(False) + '</details>')


def version_changes(runs: list[dict]) -> list[dict]:
    """An event between two runs on different Odoo versions ('Odoo 17 → 19'), halfway between their dates."""
    found = []
    for before, after in zip(runs, runs[1:]):
        if before.get('odoo') and after.get('odoo') and before['odoo'] != after['odoo']:
            start, end = code_date(before), code_date(after)
            if start and end:
                found.append({'date': (start + (end - start) / 2).isoformat(), 'event': f"Odoo {before['odoo']} → {after['odoo']}"})
    return found


def open_findings(run: dict, reviewed: dict, off=()) -> Optional[int]:
    """The security findings of a run not reviewed (with today's reviewed.toml), those of the rules switched off left
    out, None when it has no review."""
    found = run.get('security')
    return None if found is None else sum(1 for rule, ids in found.items() if rule not in off for i in ids if i not in reviewed)


def _findings_detail(run: dict, reviewed: dict, off=()) -> str:
    """The findings to review of a run, rule by rule (tooltip of a point of the security chart)."""
    titles = {r.key: r.title for r in security.RULES}
    counts = [(titles.get(key, key), sum(1 for i in ids if i not in reviewed))
              for key, ids in (run.get('security') or {}).items() if key not in off]
    return ", ".join(f"{title}: {n}" for title, n in counts if n)


def _trend(runs: list[dict], events: list[dict] = (), measures: list[str] = (), choice: Optional[dict] = None,
           reviewed: Optional[dict] = None, off=(), hidden: int = 0) -> str:
    """The trend of the commits recorded by jsa backfill (`runs`, those of the branch; `hidden`: those of other
    branches), on the same charts whatever their Odoo version (a dashed line where it changes); coverage, failed
    tests and not installable addons have two lines, per module and whole. `events`: {date, event} (backfill.toml).
    `measures`: the labels of [[report.measures]]. `choice`: [report] trends (the charts shown: by default all, the
    measures last) and trends_open (unfolded at first: by default TRENDS_OPEN). The unfolded charts
    come first in the order of trends_open, then the others in the order of trends. `reviewed`: the security findings
    found fine (reviewed.toml): the security chart counts the others, in every run."""
    choice, reviewed = choice or {}, reviewed or {}
    listed = choice.get('trends', [key for key, *_ in TREND_CHARTS] + list(measures))
    opened = [name for name in choice.get('trends_open', TRENDS_OPEN) if name in listed]
    unfolded = set(opened)
    # the unfolded charts first, in the order of trends_open, then the folded ones in the order of trends
    shown_charts = opened + [name for name in listed if name not in unfolded]
    runs = sorted(runs, key=lambda r: code_date(r) or datetime.min)  # in the order of their code
    count, runs = len(runs), runs[-30:]
    elsewhere = f" ({hidden} recorded in other branches not shown)" if hidden else ""
    how = ('The trend shows the commits recorded with <code>jsa backfill</code>: list in <code>backfill.toml</code> '
           'the commits to record (a release, the first of each month...) and the events (<code>[[events]]</code> date '
           'and event, or <code>event</code> on a commit), then run <code>jsa backfill</code>. '
           '<code>jsa structure</code> never adds to it.')
    if not shown_charts:
        return ""
    if len(runs) < 2:
        return _section('trends', 'Trend of the recorded commits',
                        (f"{count} commit recorded" if count else "no commit recorded yet") + elsewhere,
                        f'<p class="meta" style="margin:0">{how} Two recorded commits make a trend.</p>')
    builtin = {key: (title, unit, both) for key, title, unit, both in TREND_CHARTS}

    def section(name: str) -> str:
        if name == 'security':
            title, unit, _ = builtin[name]
            return _trend_section(name, title, unit, name in unfolded, runs, events,
                                  lambda r: open_findings(r, reviewed, off), custom=True,
                                  detail=lambda r: _findings_detail(r, reviewed, off))
        if name == 'mutation':  # only when jsa backfill --mutation was used
            title, unit, _ = builtin[name]
            return _trend_section(name, title, unit, name in unfolded, runs, events, lambda r: run_mutation(r) or (None, None),
                                  custom=any(r.get('mutation') for r in runs), detail=_mutation_detail, names=MUTATION_LINES,
                                  later="measured on the recorded commits by the next jsa backfill --mutation")
        if name in builtin:
            title, unit, both = builtin[name]
            if both:
                return _trend_section(name, title, unit, name in unfolded, runs, events,
                                      lambda r: (r.get(name), r.get(f"{name}_whole")), names=LINES)
            return _trend_section(name, title, unit, name in unfolded, runs, events, lambda r: r.get(name))
        if name in measures:  # data-chart: an id, the label may hold any character
            return _trend_section(f"m{list(measures).index(name)}", name, "", name in unfolded, runs, events,
                                  lambda r: (r.get('measures') or {}).get(name), custom=True)
        return ""  # a measure removed from config.toml

    last, day = runs[-1], lambda r: str(r.get('code_date') or r.get('date', ''))[:10]
    facts = [f"{plural(count, 'commit')} recorded, from {day(runs[0])} to {day(last)}{elsewhere}"]
    if last.get('coverage') is not None:
        facts.append(f"coverage {number(last['coverage'])}%" + (f" (whole {number(last['coverage_whole'])}%)"
                                                               if last.get('coverage_whole') is not None else ""))
    if last.get('loc') is not None:
        facts.append(f"{last['loc']:,} lines of code")
    return _section('trends', 'Trend of the recorded commits', " · ".join(facts), "".join(section(name) for name in shown_charts)
            + f'<p class="meta" style="margin:8px 0 0">One point per recorded commit of this branch, at its date, every '
            'Odoo version together (a dashed line where it changes). Two lines for what is measured both ways: '
            '<strong>per module</strong> (each addon alone with its dependencies, its own tests) and <strong>whole</strong> '
            '(all the addons installed and tested together, like production). '
            + ('The mutation score is the share of the changes of the code that the tests notice, all the addons together. '
               if any(r.get('mutation') for r in runs) else '') + 'Click a title to fold or unfold its chart. '
            f'Each chart is zoomed on its values: "Axis from 0" draws it from 0. {how} To forget a commit, take it out of '
            '<code>backfill.toml</code>.</p>')


def needs_attention(state: dict, summary: dict, old_summary: Optional[dict], diff: Optional[dict], old_date: Optional[str],
                    meta: dict) -> str:
    """The section Needs attention of the report `render` makes with the same arguments (also in the text made for an AI
    agent, ai.py)."""
    # what is new since the report compared with: security findings (by rule) and their number gone; the changes no
    # test notices, new since the previous 'jsa mutation' of their addon
    reviewed, before, off = meta.get('reviewed') or {}, meta.get('security_before'), meta.get('security_off') or []
    titles = {r.key: r.title for r in security.RULES}
    current = {f['id'] for e in state.values() for f in e.get('security') or []}
    fresh_findings = Counter(titles.get(f['rule'], f['rule']) for e in state.values() for f in e.get('security') or []
                             if before is not None and f['id'] not in before and f['id'] not in reviewed)
    gone_findings = sum(1 for i, rule in (before or {}).items() if i not in current and i not in reviewed and rule not in off)
    results, outdated = meta.get('mutation') or {}, meta.get('mutation_outdated') or {}
    reviewed_changes = meta.get('reviewed_changes') or {}
    survivors = {addon: n for addon, result in results.items()
                 if (n := sum(1 for m in result.get('mutants', []) if m.get('status') == 'survived' and m.get('new')
                              and m['id'] not in reviewed_changes))}
    # the [[mutation]] lines of reviewed.toml whose change no test misses anymore (the user's request 2026-12-06, like
    # the security review): its code changed or was removed (a new id), a test notices it now, its addon not measured
    missed = {m['id'] for result in [*results.values(), *outdated.values()] for m in result.get('mutants', [])
              if m.get('status') == 'survived'}
    stale_changes = sorted(reviewed_changes.keys() - missed) if results or outdated else []
    if old_summary and meta.get('coverage_outdated'):  # the total is that of the other addons: not a coverage going down
        old_summary = {**old_summary, 'coverage': None, 'coverage_whole': None}
    if old_summary and any(e.get('coverage') is not None and not e.get('whole') for e in state.values()):  # --changed
        old_summary = {**old_summary, 'coverage_whole': None}
    return _attention(state, summary, old_summary, diff, old_date, meta.get('standard_tests'),
                      (dict(fresh_findings), gone_findings), survivors, meta.get('database'), stale_changes)


def render(state: dict, summary: dict, old_summary: Optional[dict], diff: Optional[dict], old_date: Optional[str],
           runs: list[dict], events: list[dict], graphs: dict, meta: dict) -> str:
    """`runs`: the commits recorded by jsa backfill in the branch of the code, `events` those of backfill.toml."""
    measured = lambda e: isinstance(e.get('coverage'), int) and e['coverage'] >= 0
    enterprise = report.enterprise_dependencies(state)
    mutation = meta.get('mutation') or {}
    score = lambda name: mutation_score_all(mutation[name]) if name in mutation else None
    data = {'addons': {name: {'status': report.status(e), 'color': coverage_color(e['coverage']) if measured(e) else None,
                              'mutation': None if score(name) is None else coverage_color(score(name)),
                              'older': {'color': bool(e.get('older')),
                                        'mutation': score(name) is not None and bool(mutation[name].get('older'))},
                              'tip': _tip(e, mutation.get(name), name in (meta.get('mutation_outdated') or {}),
                                          name in (meta.get('coverage_outdated') or ()))}
                     for name, e in state.items()},
            'enterprise': sorted({module for e in state.values() for module in e.get('enterprise') or []}),
            'duplicates': graphs.get('duplicates', [])}
    when = meta['generated_at'][:16].replace('T', ' ')
    # measured now: the measures are compared with the most recent recorded commit of the branch (not the commit of
    # the code itself when it has no change: it is the same code)
    branch = meta.get('branch') or {}
    runs = sorted(runs, key=lambda r: code_date(r) or datetime.min)
    earlier = [r for r in runs if not (r['commit'] == branch.get('commit') and not branch.get('dirty'))] \
        if meta.get('measured') else []
    where = (f'<p class="meta small">{"branch <strong>" + E(branch["branch"]) + "</strong> · " if branch.get("branch") else ""}'
             f'commit {E(branch["commit"][:9])} of {E(branch["date"][:16].replace("T", " "))}'
             + (' · with uncommitted changes' if branch.get('dirty') else '') + '</p>') if branch.get('commit') else ""
    older = sum(1 for name, e in state.items() if e.get('older') or mutation.get(name, {}).get('older'))
    if meta.get('changed_only'):
        how = (f"coverage of the addons that changed measured per module with profile <strong>{E(str(meta['profile']))}</strong>, "
               "the last measure is shown for the others")
    elif meta.get('measured'):
        how = (f"coverage measured per module and whole with profile <strong>{E(str(meta['profile']))}</strong>")
    elif summary['measured']:
        how = "coverage not measured in this run: the last measure is shown for the addons whose code did not change"
    else:
        how = "coverage not measured (run with <code>-c -p &lt;profile&gt;</code>)"
    if older:
        how += f" · {plural(older, 'addon')} marked ≈: measured before a change in an addon they depend on"
    reviewed, before, off = meta.get('reviewed') or {}, meta.get('security_before'), meta.get('security_off') or []
    results, outdated = meta.get('mutation') or {}, meta.get('mutation_outdated') or {}
    reviewed_changes = meta.get('reviewed_changes') or {}
    return "".join([
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>Codebase report</title><style>{CSS}{DB_CSS if meta.get("database") else ""}</style><style id="graph-css">{GRAPH_CSS}</style></head><body><main>',
        f'<h1>Codebase report</h1><p class="meta">Generated {E(when)} · {how}</p>{where}',
        _tiles(summary, old_summary, earlier, data['enterprise']),
        needs_attention(state, summary, old_summary, diff, old_date, meta),
        _security(state, reviewed, before, off), _standard(meta.get('standard_tests')),
        _database(meta.get('database'), graphs.get('groups')),
        _table(state, enterprise, reviewed, results, diff, before, reviewed_changes, outdated,
               meta.get('coverage_outdated') or ()),
        _graph(graphs, bool(results), older > 0),
        _trend(runs, events, meta.get('measures') or [], meta.get('trends'), reviewed, off, meta.get('hidden_runs') or 0),
        '<footer>Files next to this report: <code>state.json</code> (last results, reused for unchanged addons), '
        '<code>ai/</code> (this report as text, for an AI agent), <code>runs/</code> (one file per commit recorded by <code>jsa backfill</code>: the trend), '
        '<code>coverage_odoo.log</code> (full Odoo log of the last measure).</footer>',
        _how_dialog() if results or outdated else '',
        '</main><script type="application/json" id="data">', json.dumps(data).replace("</", "<\\/"), '</script>',
        f'<script>{JS}</script>' + (f'<script>{DB_JS}</script>' if meta.get('database') else '') + '</body></html>',
    ])
