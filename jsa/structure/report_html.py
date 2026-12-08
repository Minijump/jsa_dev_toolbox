"""The codebase report page: one self-contained HTML file (no network, no external library).

Sections: totals, what needs attention, then folded the trend of the commits recorded by jsa backfill, the security
review (security.py), mutation testing, the dependencies on Odoo enterprise, the tests of the standard modules; then
one sortable table of the addons (details on click) and the dependency graph (with or without standard modules).
Coverage is a continuous color from red (0%) to green (100%). States use a symbol + a label, never the color alone.
"""
import json
import math
import re
from collections import Counter
from datetime import datetime
from html import escape as E
from typing import Optional

from . import database, mutants, report, security
from .coverage import NO_REPORT, NOT_INSTALLABLE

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
GRAPH_CSS = """
.dg .node ellipse,.dg .node polygon{fill:#fcfcfb;stroke:#898781;stroke-width:1;cursor:pointer}
.dg .node text{fill:#0b0b0b;cursor:pointer}
.dg .edge path{stroke:#898781}.dg .edge polygon{stroke:#898781;fill:#898781}
.dg .edge.dup path{stroke:#b4b2a9;stroke-dasharray:2 3}.dg .edge.dup polygon{stroke:#b4b2a9;fill:#b4b2a9}
.dg .not_installable ellipse{stroke:#d03b3b;stroke-width:3}
.dg .not_measured ellipse{stroke-dasharray:4 3}
.dg .std polygon{fill:#f0efec;stroke:#c3c2b7}.dg .std text{fill:#52514e}
.dg .ent polygon{fill:#ebe9f8;stroke:#4a3aa7;stroke-width:2}.dg .ent text{fill:#2f2578}
.dg .edge.ent path{stroke:#4a3aa7;stroke-dasharray:5 3}.dg .edge.ent polygon{stroke:#4a3aa7;fill:#4a3aa7}
.dg .flag circle{fill:#ec835a;stroke:#fcfcfb;stroke-width:1.5}
.dg .flag text{fill:#fff;font-size:12px;font-weight:700;font-family:Helvetica,Arial,sans-serif}
.dg.focus .node:not(.on),.dg.focus .edge:not(.on){opacity:.12}
.dg .edge.on path{stroke:#0b0b0b;stroke-width:2}.dg .edge.on polygon{stroke:#0b0b0b;fill:#0b0b0b}
"""

CSS = """
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;--grid:#e1e0d9;
--axis:#c3c2b7;--border:rgba(11,11,11,.10);--accent:#2a78d6;--good:#0ca30c;--serious:#ec835a;--critical:#d03b3b;
--hover:rgba(11,11,11,.04);--ent:#4a3aa7;--line2:#b8641f}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#fff;--ink2:#c3c2b7;
--grid:#2c2c2a;--axis:#383835;--border:rgba(255,255,255,.10);--accent:#3987e5;--hover:rgba(255,255,255,.05);--ent:#9085e9;--line2:#e8964f}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1280px;margin:0 auto;padding:24px 20px 60px}
h1{font-size:22px;margin:0}h2{font-size:16px;margin:0 0 12px}
.meta{color:var(--ink2);margin:4px 0 20px}.meta.small{font-size:12px;margin:-16px 0 20px}
section{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:16px 18px;margin-bottom:16px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:16px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .label{color:var(--ink2);font-size:13px}.tile .value{font-size:28px;font-weight:600;margin:2px 0}
.tile .sub{color:var(--muted);font-size:12px}
.st{white-space:nowrap}.st b{font-weight:400;display:inline-block;width:1.3em;text-align:center}
.good b{color:var(--good)}.serious b{color:var(--serious)}.critical b{color:var(--critical)}.muted b{color:var(--muted)}
ul{margin:0;padding-left:20px}li{margin:3px 0}
code{font:12px ui-monospace,Consolas,monospace;background:var(--hover);padding:1px 4px;border-radius:4px}
.controls{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
input[type=search],select,button{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--axis);
border-radius:6px;padding:5px 9px}
button{cursor:pointer}button:hover{background:var(--hover)}
table{border-collapse:collapse;width:100%}
table.plain th{cursor:default}
th{text-align:left;color:var(--ink2);font-weight:600;font-size:13px;padding:7px 10px;border-bottom:1px solid var(--axis);
cursor:pointer;user-select:none;white-space:nowrap}
th.num,td.num{text-align:right;font-variant-numeric:tabular-nums}
th[aria-sort=ascending]::after{content:" ▲";font-size:10px}th[aria-sort=descending]::after{content:" ▼";font-size:10px}
td{padding:7px 10px;border-bottom:1px solid var(--grid);vertical-align:middle}
tbody.addon>tr:first-child{cursor:pointer}tbody.addon>tr:first-child:hover{background:var(--hover)}
tbody.addon>tr.detail{display:none}tbody.addon.open>tr.detail{display:table-row}
tbody.addon.open>tr:first-child td{border-bottom:none}
.detail td{background:var(--hover);color:var(--ink2);padding:10px 14px 14px 34px}
.detail h3{font-size:13px;margin:10px 0 4px;color:var(--ink)}.detail h3:first-child{margin-top:0}
.name::before{content:"▸";display:inline-block;width:16px;color:var(--muted)}
.open .name::before{content:"▾"}
.meter{display:inline-block;width:110px;height:8px;border-radius:4px;background:var(--grid);vertical-align:middle;
margin-right:8px;overflow:hidden}
.meter span{display:block;height:100%;border-radius:4px}
.cov{white-space:nowrap;font-variant-numeric:tabular-nums}.whole{display:block;color:var(--muted);font-size:12px}
.pos{color:var(--good)}.neg{color:var(--critical)}
.depgraph{background:#fcfcfb;border:1px solid var(--border);border-radius:8px;overflow:auto;max-height:78vh;padding:8px}
.depgraph svg{display:block;height:auto}
.ent b{color:var(--ent)}
.legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--ink2);font-size:12px;margin:10px 0 0}
.legend .grad{display:inline-block;width:120px;height:12px;border-radius:3px;vertical-align:-2px;margin:0 5px;background:linear-gradient(90deg,hsl(0,55%,58%),hsl(60,55%,58%),hsl(120,55%,58%))}
.legend .dot{background:#ec835a;color:#fff;font-weight:700;font-size:10px;line-height:14px;text-align:center;font-style:normal;border-color:#ec835a}
.legend i{display:inline-block;width:14px;height:14px;border-radius:50%;vertical-align:-3px;margin-right:4px;border:1px solid #898781}
details.trend{border-top:1px solid var(--grid)}details.trend:first-child{border-top:none}
details.trend summary{display:grid;grid-template-columns:10px minmax(120px,290px) 80px 1fr;gap:14px;align-items:baseline;
padding:9px 0;cursor:pointer;list-style:none}
details.trend summary::-webkit-details-marker{display:none}
details.trend summary::before{content:"▸";color:var(--muted)}details.trend[open] summary::before{content:"▾"}
details.trend summary:hover .tname{color:var(--accent)}
.tname{font-weight:600}.tnow{font-weight:600;font-variant-numeric:tabular-nums}.tnote{color:var(--ink2);font-size:13px}
.chart{display:block;width:100%;height:auto;margin:0 0 10px}
.chart text{fill:var(--muted);font-size:11px}
.chart .last{fill:var(--ink);font-size:12px;font-weight:600}
.chart .event line{stroke:var(--ink2);stroke-dasharray:4 3}.chart .event text{fill:var(--ink2);font-size:11px}
.chart .gridline{stroke:var(--grid)}.chart .axisline{stroke:var(--axis)}
.chart polyline{fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoin:round}
.chart .dot{fill:var(--accent);stroke:var(--surface);stroke-width:2}.chart .hit{fill:transparent}
.chart .hit:hover+.dot{r:6}
.chart polyline.l1{stroke:var(--line2);stroke-dasharray:7 4}.chart .dot.l1{fill:var(--line2)}.chart .last.l1{fill:var(--line2)}
.lines{display:flex;gap:16px;color:var(--ink2);font-size:12px;margin-right:auto}.lines i{display:inline-block;width:20px;border-top:2px solid var(--accent);vertical-align:4px;margin-right:6px}.lines i.l1{border-top:2px dashed var(--line2)}
details.trend svg.full,details.trend.from0 svg.zoomed{display:none}details.trend.from0 svg.full{display:block}
.axisbar{display:flex;justify-content:flex-end;align-items:center}button.axis{font-size:12px;padding:2px 8px}
ul.findings{padding:0;margin:8px 0 0}
.finding{list-style:none;margin:8px 0;padding:8px 12px;border:1px solid var(--grid);border-radius:8px}
.finding[hidden]{display:none}
.finding .why{color:var(--ink2);margin:2px 0}
.finding pre{font:12px ui-monospace,Consolas,monospace;background:var(--hover);padding:4px 8px;border-radius:4px;margin:4px 0 6px;
white-space:pre-wrap;word-break:break-word}
.tag{display:inline-block;font-size:11px;font-weight:600;border-radius:4px;padding:0 6px;margin-right:6px;background:var(--serious);color:#fff}
button.copy{font-size:12px;padding:2px 8px}
details.rule{border-top:1px solid var(--grid)}
details.rule>summary{display:grid;grid-template-columns:10px minmax(220px,400px) 120px 1fr;gap:12px;align-items:baseline;
padding:8px 0;cursor:pointer;list-style:none}
details.rule>summary::-webkit-details-marker{display:none}
details.rule>summary::before{content:"▸";color:var(--muted)}details.rule[open]>summary::before{content:"▾"}
details.rule>summary:hover .rname{color:var(--accent)}
.rname{font-weight:600}.rkind{color:var(--ink2);font-size:13px}.rcount{font-variant-numeric:tabular-nums}
details.rule>p{color:var(--ink2);margin:4px 0 6px 22px;max-width:900px}details.rule>ul.findings{margin-left:22px}
details.reviewed{margin:0 0 10px 22px}details.reviewed>summary{cursor:pointer}
details.rule.mutated>summary{grid-template-columns:10px minmax(180px,320px) 340px 1fr}.mbody{margin-left:22px}
.scores{color:var(--ink2);margin:0 0 6px}.scores p{margin:0 0 4px}.scores ul{margin:0 0 6px;padding-left:22px}
details.how{margin:0 0 12px}details.how>summary{cursor:pointer;color:var(--ink2)}
details.how table{margin:8px 0}details.how td{vertical-align:top}details.how td:first-child{white-space:nowrap}details.how>p{color:var(--ink2);margin:4px 0 0}
th.tight,td.tight{width:1%;white-space:nowrap}
details.part{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:0 18px;margin-bottom:16px}
details.part>summary{display:flex;gap:16px;align-items:baseline;flex-wrap:wrap;padding:14px 0;cursor:pointer;list-style:none}
details.part>summary::-webkit-details-marker{display:none}
details.part>summary::before{content:"▸";color:var(--muted)}details.part[open]>summary::before{content:"▾"}
details.part>summary h2{margin:0}details.part>summary:hover h2{color:var(--accent)}
.psum{color:var(--ink2)}.pbody{padding:0 0 16px}
a{color:var(--accent)}
.whole.bad{color:var(--serious)}
footer{color:var(--muted);font-size:12px;margin-top:8px}
"""

JS = r"""
const D = JSON.parse(document.getElementById('data').textContent);
// ----- table: open details, sort, filter
const table = document.getElementById('addons');
if (table) {
  table.addEventListener('click', e => {
    const row = e.target.closest('tbody.addon > tr:first-child');
    if (row) row.parentNode.classList.toggle('open');
  });
  table.querySelectorAll('th').forEach(th => th.addEventListener('click', () => {
    const key = th.dataset.key, asc = th.getAttribute('aria-sort') !== 'ascending';
    table.querySelectorAll('th').forEach(o => o.removeAttribute('aria-sort'));
    th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
    const value = b => key === 'name' ? b.dataset.name : parseFloat(b.dataset[key]);
    [...table.querySelectorAll('tbody.addon')]
      .sort((a, b) => (value(a) > value(b) ? 1 : value(a) < value(b) ? -1 : 0) * (asc ? 1 : -1))
      .forEach(b => table.appendChild(b));
  }));
  const search = document.getElementById('search'), only = document.getElementById('only');
  const filter = () => table.querySelectorAll('tbody.addon').forEach(b => {
    const match = only.value === 'enterprise' ? b.dataset.ent > 0 : (!only.value || b.dataset.status === only.value);
    const shown = b.dataset.name.includes(search.value.trim().toLowerCase()) && match;
    b.style.display = shown ? '' : 'none';
  });
  search.addEventListener('input', filter); only.addEventListener('change', filter);
}
// ----- graph (graphviz names its root group "graph": the container is "depgraph", the styled svg is "dg")
const SVG = 'http://www.w3.org/2000/svg', DUPLICATES = new Set(D.duplicates), painted = [];  // [ellipse, addon]
document.querySelectorAll('.depgraph').forEach(box => {
  const svg = box.querySelector('svg'), nodes = {}, edges = [];
  svg.classList.add('dg');
  box.querySelectorAll('g.node').forEach(g => {
    const name = g.querySelector('title').textContent, a = D.addons[name];
    nodes[name] = g;
    if (!a) {
      const ent = D.enterprise.includes(name);
      g.classList.add('std'); g.classList.toggle('ent', ent);
      if (ent) g.querySelector('text').textContent = '◆ ' + name;
      g.querySelector('title').textContent = name + (ent ? ' (Odoo enterprise module)' : ' (standard module)');
      return;
    }
    g.classList.add(a.status);
    const shape = g.querySelector('ellipse'), text = g.querySelector('text');
    painted.push([shape, a]);  // filled by its coverage, or its mutation score: red -> green (see paint)
    if (a.status === 'not_installable') text.textContent = '✖ ' + text.textContent;
    if (a.status === 'failing') {  // a flag on the addon, its color still shows the coverage
      const flag = document.createElementNS(SVG, 'g'), dot = document.createElementNS(SVG, 'circle'), mark = document.createElementNS(SVG, 'text');
      const x = +shape.getAttribute('cx') + shape.getAttribute('rx') * 0.72, y = +shape.getAttribute('cy') - shape.getAttribute('ry') * 0.72;
      flag.setAttribute('class', 'flag');
      dot.setAttribute('cx', x); dot.setAttribute('cy', y); dot.setAttribute('r', 8);
      mark.setAttribute('x', x); mark.setAttribute('y', y + 4); mark.setAttribute('text-anchor', 'middle'); mark.textContent = '!';
      flag.append(dot, mark); g.append(flag);
    }
    g.querySelector('title').textContent = name + ' - ' + a.tip;
  });
  box.querySelectorAll('g.edge').forEach(g => {
    const [from, to] = g.querySelector('title').textContent.split('->');
    edges.push({g, from, to});
    g.classList.toggle('ent', D.enterprise.includes(to));
    g.classList.toggle('dup', DUPLICATES.has(from + '->' + to));
  });
  const focus = names => {
    svg.classList.toggle('focus', names.size > 0);
    Object.entries(nodes).forEach(([n, g]) => g.classList.toggle('on', names.has(n)));
    edges.forEach(e => e.g.classList.toggle('on', names.has(e.from) && names.has(e.to)));
  };
  let current = null;
  box.addEventListener('click', e => {
    const g = e.target.closest('g.node');
    const name = g && Object.keys(nodes).find(n => nodes[n] === g);
    if (!name || name === current) { current = null; return focus(new Set()); }
    current = name;  // the addon, what it depends on and what depends on it
    focus(new Set([name, ...edges.filter(x => x.from === name).map(x => x.to), ...edges.filter(x => x.to === name).map(x => x.from)]));
  });
  box.find = text => focus(new Set(text ? Object.keys(nodes).filter(n => n.includes(text)) : []));
  const natural = parseFloat(svg.getAttribute('width')) || 800;
  svg.removeAttribute('height');
  box.zoom = factor => {  // 0: natural size, shrunk to fit the page if needed
    box.scale = factor ? (box.scale || 1) * factor : 1;
    svg.style.width = natural * box.scale + 'pt';
    svg.style.maxWidth = factor ? 'none' : '100%';
  };
  box.zoom(0);
});
const paint = by => painted.forEach(([shape, a]) => shape.style.fill = a[by] || '');  // none: not measured
paint('color');
// ----- security review, mutation testing: the lines to copy into reviewed.toml
document.querySelectorAll('button.copy').forEach(btn => btn.addEventListener('click', () => {
  const text = btn.dataset.copy, label = btn.textContent;
  const done = () => { btn.textContent = 'Copied: paste it into reviewed.toml, then say why in reason'; setTimeout(() => btn.textContent = label, 2500); };
  const byHand = () => {  // file:// pages may not have the clipboard API
    const area = document.createElement('textarea');
    area.value = text; document.body.append(area); area.select();
    try { document.execCommand('copy'); done(); } catch (e) { window.prompt('Copy these lines:', text); }
    area.remove();
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, byHand); else byHand();
}));
// ----- the sections that fold: a link to one (#security) opens it
const openPart = id => { const d = id && document.getElementById(id); if (d && d.tagName === 'DETAILS') d.open = true; };
document.addEventListener('click', e => { const a = e.target.closest('a[href^="#"]'); if (a) openPart(a.getAttribute('href').slice(1)); });
window.addEventListener('hashchange', () => openPart(location.hash.slice(1))); openPart(location.hash.slice(1));
// a chart zoomed on its values (at first) or from 0
document.querySelectorAll('details.trend button.axis').forEach(btn => btn.addEventListener('click', () => {
  const section = btn.closest('details.trend'), from0 = section.classList.toggle('from0');
  btn.textContent = from0 ? 'Zoom on the values' : 'Axis from 0';
}));
const graphs = () => [...document.querySelectorAll('.depgraph')];
const std = document.getElementById('std'), dup = document.getElementById('dup');
if (std) {
  const show = () => {  // one picture per choice: standard modules or not, duplicate links or not
    const id = 'graph-' + (std.checked ? 'all' : 'custom') + (dup.checked ? '-dup' : '');
    graphs().forEach(b => b.style.display = b.id === id ? '' : 'none');
    const count = D.duplicates.filter(link => std.checked || link.split('->')[1] in D.addons).length;
    document.getElementById('dupcount').textContent = ` (${count})`;
  };
  std.addEventListener('change', show); dup.addEventListener('change', show); show();
  const colorby = document.getElementById('colorby');
  if (colorby) colorby.addEventListener('change', () => {
    const chosen = colorby.selectedOptions[0];
    paint(colorby.value);
    document.getElementById('colorname').textContent = chosen.dataset.name;
    document.getElementById('colornone').textContent = chosen.dataset.none;
  });
  document.getElementById('gsearch').addEventListener('input', e => graphs().forEach(b => b.find(e.target.value.trim().toLowerCase())));
  document.querySelectorAll('[data-zoom]').forEach(btn => btn.addEventListener('click', () => graphs().forEach(b => b.zoom(parseFloat(btn.dataset.zoom)))));
  // the graph as shown (standard modules or not, current selection) as a PNG image, twice its size to stay sharp
  document.getElementById('download').addEventListener('click', () => {
    const svg = graphs().find(b => b.style.display !== 'none').querySelector('svg'), copy = svg.cloneNode(true);
    const {width, height} = svg.viewBox.baseVal, style = document.createElementNS(SVG, 'style');
    style.textContent = document.getElementById('graph-css').textContent;
    copy.removeAttribute('style'); copy.setAttribute('width', width); copy.setAttribute('height', height); copy.prepend(style);
    const image = new Image();
    image.onload = () => {
      const canvas = document.createElement('canvas'), link = document.createElement('a');
      canvas.width = width * 2; canvas.height = height * 2;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#fcfcfb'; ctx.fillRect(0, 0, canvas.width, canvas.height); ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      link.download = 'dependency_graph.png'; link.href = canvas.toDataURL('image/png'); link.click();
    };
    image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(copy));
  });
}
"""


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


def _coverage_html(entry: dict, change: Optional[int] = None) -> str:
    """The coverage per module (a meter, its change since the report compared with), then the whole one."""
    coverage, whole = entry.get('coverage'), _percent(entry.get('whole') or {})
    whole = f'<span class="whole" title="With all the addons installed and tested together">whole {whole}</span>' if whole else ""
    change = (f' <span class="{"pos" if change > 0 else "neg"}" title="Since the report compared with">{change:+d}</span>'
              if change else "")
    if coverage == NOT_INSTALLABLE and entry.get('statements'):
        return '<span class="muted" title="Its tests never ran: counted as 0% in the total">0%</span>' + whole
    if coverage is None or coverage == NOT_INSTALLABLE:
        return '<span class="muted">–</span>' + whole
    if coverage == NO_REPORT:
        return '<span class="muted">no python code</span>'
    return (f'<span class="cov"><span class="meter"><span style="width:{coverage}%;background:{coverage_color(coverage)}"></span>'
            f'</span>{coverage}%{change}</span>{whole}')


def _tests_html(entry: dict, newly: int = 0) -> str:
    """Status, tests and failures in one cell (the user, 2026-11-26: they were in three columns): per module, `newly`
    failing since the report compared with, then the whole run when it differs."""
    status = report.status(entry)
    if status == 'not_measured':
        return '<span class="st muted"><b>–</b>not measured</span>'
    if status == 'not_installable':
        return '<span class="st critical"><b>✖</b>not installable</span>'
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
    return main + line


def _tip(entry: dict, mutation: Optional[dict] = None) -> str:
    """Tooltip of an addon in the graph. mutation: the result of its last jsa mutation."""
    state = report.status(entry)
    parts = [STATUS[state][0].lower()]
    if isinstance(entry.get('coverage'), int) and entry['coverage'] >= 0:
        whole = _percent(entry.get('whole') or {})
        parts.append(f"{entry['coverage']}% coverage" + (f" (whole {whole})" if whole else ""))
    if state in ('ok', 'failing'):
        tests = entry.get('tests', 0)
        parts.append(f"{tests} test{'s' if tests != 1 else ''}" + (f", {len(entry['failed'])} failed" if entry.get('failed') else ""))
    if mutation and mutation_score_all(mutation) is not None:
        reached = mutation_score(mutation)
        parts.append(f"mutation score {mutation_score_all(mutation)}% of all the changes"
                     + (f" ({reached}% of those reached)" if reached is not None else ""))
    return ", ".join(parts + [f"{entry.get('loc', 0):,} lines"])


def _delta(new, old, unit: str = "", decimals: int = 0, compared: str = "the previous report", short: bool = False) -> str:
    """'+300 since last run' ('+1' when short), the exact comparison in its tooltip; '' when nothing changed."""
    if new is None or old is None or new == old:
        return ""
    text = f"{new - old:+,.{decimals}f}{unit}" + ("" if short else " since last run")
    return f'<span title="Compared with {E(compared)}">{text}</span>'


def _tiles(summary: dict, old: Optional[dict], earlier: list[dict] = ()) -> str:
    """`old`: the summary of the previous report, for what does not depend on the tests (addons, lines of code).
    `earlier`: the runs before this one, for the measures (none when this report did not measure anything): each is
    compared with the most recent recorded commit (jsa backfill) that has it.
    Each tile: a label, the value (per module), at most two short lines (the change since the last run, the value
    whole: all the addons installed and tested together)."""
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
    tiles = [
        ("Addons", f"{summary['addons']}", [report_delta('addons')]),
        ("Lines of code", f"{summary['loc']:,}", [report_delta('loc'), "excl. tests, po, migrations"]),
        ("Coverage", coverage, [measure('coverage', " pts", 1), whole('coverage_whole', "{:.0f}%")],
         "Branch coverage of the code inside functions, per module: each addon alone with its dependencies and its own "
         "tests. Whole: all the addons installed and tested together"),
        ("Tests passed", f"{passed:,} / {summary['tests']:,}" if summary['tests'] else "–",
         [with_change(f"{summary['failed']} failed", measure('failed', short=True)), whole('failed_whole', "{} failed")],
         "Per module; whole: the tests failing with all the addons installed together"),
        ("Not installable", f"{summary['not_installable']}", [measure('not_installable'), whole('not_installable_whole', "{}")],
         "Per module (alone with its dependencies); whole: with all the addons"),
        ("Enterprise dependencies", "–" if enterprise is None else f"{enterprise}",
         ["no enterprise folder in config.toml"] if enterprise is None else [report_delta('enterprise'), "addons using it directly"]),
    ]
    return '<div class="tiles">' + "".join(
        f'<div class="tile"{f" title={chr(34)}{E(tip[0])}{chr(34)}" if tip else ""}><div class="label">{label}</div>'
        f'<div class="value">{value}</div>' + "".join(f'<div class="sub">{line}</div>' for line in lines if line) + '</div>'
        for label, value, lines, *tip in tiles) + '</div>'


def _part(key: str, title: str, summary: str, body: str, is_open: bool = False) -> str:
    """A section of the page that folds (the user, 2026-11-26: what needs attention on top, then the detailed
    sections, each folded with a summary of its content; the table and the graph stay open). A link to #key opens it."""
    return (f'<details class="part" id="{key}"{" open" if is_open else ""}><summary><h2>{E(title)}</h2>'
            f'<span class="psum">{summary}</span></summary><div class="pbody">{body}</div></details>')


def _attention(state: dict, summary: dict, old_summary: Optional[dict], diff: Optional[dict], since: Optional[str],
               standard: Optional[dict] = None, findings: tuple = ({}, 0), survivors: Optional[dict] = None,
               scan: Optional[dict] = None) -> str:
    """Needs attention, on top and open: what got worse since the report compared with (tagged new, first), then
    what is still wrong, and what got better in one line. `findings`: ({rule title: count} of the security findings
    new since then and not reviewed, how many are gone); `survivors`: {addon: count} of the changes no test notices,
    new since the previous 'jsa mutation' of that addon and not reviewed. The sections below and the table say more."""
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
        items.append((True, f'<span class="st serious"><b>⚠</b>Security review</span> {new}<a href="#security">{sum(fresh_findings.values())} new security finding(s) to '
                            'review</a>: ' + ", ".join(f"{E(title)} ({n})" for title, n in fresh_findings.items())))
    if survivors:
        items.append((True, f'<span class="st serious"><b>⚠</b>Mutation testing</span> {new}<a href="#mutation">{sum(survivors.values())} new change(s) no test notices</a>: '
                            + ", ".join(f"{E(addon)} ({n})" for addon, n in sorted(survivors.items()))))
    if scan and (made := [i for i in scan['items'] if i.get('new')]):
        items.append((True, f'<span class="st serious"><b>⚠</b>Database</span> {new}<a href="#dbonly">{len(made)} new '
                            f'thing(s) not in the code</a> in {E(scan["db"])} since its previous scan: '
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
        better.append(f"{sum(len(t) for _, t in diff['fixed'])} test(s) fixed ({E(', '.join(n for n, _ in diff['fixed']))})")
    if diff.get('cant_to_could'):
        better.append("installable again: " + E(", ".join(diff['cant_to_could'])))
    if up := [(n, c) for n, _, c, *_ in diff.get('metrics_changed', []) if c and c > 0]:
        better.append("coverage up: " + ", ".join(f"{E(n)} +{c} pts" for n, c in up))
    if gone_findings:
        better.append(f"{gone_findings} security finding(s) gone")
    items.sort(key=lambda item: not item[0])  # what is new first
    fresh = sum(1 for is_new, _ in items if is_new)
    when = f"since the report of {E(since[:16].replace('T', ' '))}" if since and diff else ""
    told = ([f'<span class="neg">{fresh} new</span>'] if fresh else [f"nothing new"] if when else []) + (
        [f"{len(items) - fresh} still to fix"] if len(items) > fresh else [])
    body = (f'<ul>{"".join(f"<li>{html}</li>" for _, html in items)}</ul>' if items else
            '<p class="meta" style="margin:0">Nothing needs attention.</p>')
    if better:
        body += f'<p class="meta" style="margin:10px 0 0"><span class="pos">Better</span> {when}: {"; ".join(better)}.</p>'
    return _part('attention', 'Needs attention', (" · ".join(told) or "nothing") + (f" ({when})" if when else ""),
                 body, is_open=True)


def _standard(standard: Optional[dict]) -> str:
    """The tests of the standard modules, run with the custom addons installed (like odoo.sh)."""
    if not standard:
        return ""
    modules = standard.get('modules') or {}
    tests, failed = sum(r['tests'] for r in modules.values()), sum(len(r['failed']) for r in modules.values())
    when = E(standard.get('date', '')[:16].replace('T', ' '))
    failing = {module: r['failed'] for module, r in sorted(modules.items()) if r['failed']}
    summary = (f"{tests:,} tests in {len(modules)} standard modules, "
               + (f'<span class="neg">{failed} failed</span>' if failed else "all passed") + f" ({when})")
    body = ('<p class="meta" style="margin:0 0 8px">Run with your addons installed, like odoo.sh '
            '(<code>jsa structure -c --standard-tests</code>).</p>'
            + ('<ul>' + "".join(f"<li><strong>{E(module)}</strong>: " + ", ".join(f"<code>{E(t)}</code>" for t in tests)
                                + "</li>" for module, tests in failing.items()) + '</ul>' if failing else ''))
    return _part('standard', 'Tests of the standard modules', summary, body)


def _enterprise(enterprise: dict[str, dict[str, list[str]]], added: Optional[dict] = None) -> str:
    """Which Odoo enterprise modules the custom addons need: the work to do to run on the community edition.
    `added`: {addon: the enterprise modules it depends on directly since the report compared with}."""
    if not enterprise:
        return ""
    added = added or {}
    direct, indirect = {}, {}
    for addon, modules in enterprise.items():
        for module, via in modules.items():
            (indirect if via else direct).setdefault(module, []).append(addon)
    tag = lambda addon, module: '<span class="tag">new</span>' if module in added.get(addon, []) else ''
    rows = "".join(
        f'<tr><td><span class="st ent"><b>◆</b>{E(module)}</span></td>'
        f'<td>{", ".join(tag(addon, module) + E(addon) for addon in sorted(direct[module]))}</td>'
        f'<td>{E(", ".join(sorted(indirect.get(module, [])))) or "–"}</td></tr>' for module in sorted(direct))
    count = sum(len(modules) for modules in added.values())
    summary = f"{len(direct)} modules, {len(enterprise)} addons" + (f' (<span class="neg">+{count} new</span>)' if count else "")
    return _part('enterprise', 'Dependencies on Odoo enterprise', summary,
                 '<p class="meta" style="margin:0 0 8px">⚠ These addons would not work on the community edition of Odoo.</p>'
                 '<table class="plain"><thead><tr><th>Enterprise module</th><th>Custom addons depending on it</th>'
                 f'<th>Addons needing it through another custom addon</th></tr></thead><tbody>{rows}</tbody></table>')


def _detail(name: str, entry: dict, state: dict, used_by: list[str], enterprise: dict[str, list[str]]) -> str:
    parts = []
    if entry.get('note'):
        parts.append(f"<h3>Why it is not installable</h3>{E(entry['note'])}")
    if entry.get('failed'):
        parts.append("<h3>Failed tests</h3><ul>" + "".join(f"<li><code>{E(t)}</code></li>" for t in entry['failed']) + "</ul>")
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
    if enterprise:
        parts.append("<h3>Odoo enterprise modules it needs</h3>" + ", ".join(
            f"{E(module)} ({'direct' if not via else 'through ' + E(', '.join(via))})" for module, via in enterprise.items()))
    custom = [d for d in entry.get('depends', []) if d in state]
    standard = [d for d in entry.get('depends', []) if d not in state]
    parts.append(f"<h3>Dependencies</h3>Custom: {E(', '.join(custom)) or 'none'}<br>Standard: {E(', '.join(standard)) or 'none'}"
                 f"<br>Used by: {E(', '.join(used_by)) or 'no other custom addon'}")
    return "".join(parts)


def _table(state: dict, enterprise: dict, reviewed: Optional[dict] = None, mutation: Optional[dict] = None,
           diff: Optional[dict] = None, security_before: Optional[dict] = None) -> str:
    """The addons, not folded (the user, 2026-11-26: Status, Tests and Failed in one column, Mutation next to Coverage,
    no Used by column). What changed since the report compared with: a new addon tagged, its coverage +/-, the tests
    failing since, the security findings new since."""
    diff, reviewed = diff or {}, reviewed or {}
    used_by = {name: sorted(n for n, e in state.items() if name in e.get('depends', [])) for name in state}
    open_ = lambda e: [f for f in e.get('security') or [] if f['id'] not in reviewed]
    to_review = {name: len(open_(e)) for name, e in state.items()}
    fresh = {name: sum(1 for f in open_(e) if security_before is not None and f['id'] not in security_before)
             for name, e in state.items()}
    scores = {name: (mutation_score(result), mutation_score_all(result)) for name, result in (mutation or {}).items()}
    coverage_change = {name: change for name, _, change, *_ in diff.get('metrics_changed', []) if change}
    newly = {name: len(tests) for name, tests in diff.get('newly_failing', [])}
    columns = ([("name", "Addon", ""), ("coverage", "Coverage", "tight")]
               + ([("mutation", "Mutation", "tight")] if mutation else [])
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
        mutation_cell = (f'<td class="tight" title="Changes of its code noticed by the tests (jsa mutation): of those its '
                         f'tests reach, and of all">{"" if reached is None else f"{reached}%"}'
                         + (f'<span class="whole">{everything}% of all</span>' if everything is not None else "")
                         + '</td>') if mutation else ""
        security_cell = (f'{to_review[name] or ""}' + (f' <span class="neg" title="New since the report compared with">'
                                                       f'+{fresh[name]}</span>' if fresh[name] else ''))
        new_tag = '<span class="tag">new</span>' if name in diff.get('added', []) else ''
        bodies.append(
            f'<tbody class="addon" data-name="{E(name.lower())}" data-status="{state_name}" data-coverage="{coverage}" '
            f'data-mutation="{-1 if reached is None else reached}" data-tests="{STATUS_RANK[state_name] * 10000 - failed}" '
            f'data-loc="{entry.get("loc", 0)}" data-ent="{len(ent)}" data-security="{to_review[name]}">'
            f'<tr><td class="name">{new_tag}{E(name)}</td><td class="tight">{_coverage_html(entry, coverage_change.get(name))}</td>'
            f'{mutation_cell}<td class="tight">{_tests_html(entry, newly.get(name, 0))}</td><td class="num">{entry.get("loc", 0):,}</td>'
            f'<td class="num" title="{E(", ".join(ent))}">{len(ent) or ""}</td>'
            f'<td class="num" title="Security findings to review">{security_cell}</td></tr>'
            f'<tr class="detail"><td colspan="{len(columns)}">{_detail(name, entry, state, used_by[name], ent)}</td></tr></tbody>')
    options = "".join(f'<option value="{name}">{label}</option>' for name, (label, _, _) in STATUS.items())
    options += '<option value="enterprise">Needs Odoo enterprise</option>'
    return (f'<section><h2>Addons ({len(state)})</h2><div class="controls">'
            '<input type="search" id="search" placeholder="Filter by name" aria-label="Filter addons by name">'
            f'<select id="only" aria-label="Filter by status"><option value="">All statuses</option>{options}</select>'
            '<span class="meta" style="margin:0">Click a row for the details, a column title to sort.</span></div>'
            f'<table id="addons"><thead><tr>{head}</tr></thead>{"".join(bodies)}</table></section>')


def _change(new: int, gone: int) -> str:
    """'+2 new, −1 gone' since the previous report ('' when nothing changed)."""
    parts = ([f'<span class="neg">+{new} new</span>'] if new else []) + ([f'<span class="pos">−{gone} gone</span>'] if gone else [])
    return ", ".join(parts)


def _security(state: dict, reviewed: dict, before: Optional[dict], off=()) -> str:
    """The security review, one fold per rule: in its summary, how many findings to review and the change since the
    previous report (+ new, − gone); inside, what it looks for (the docstring of its function), its findings (the new
    ones first), those reviewed (folded, with their reason). Then the stale lines of reviewed.toml and the rules
    switched off in config.toml. `before`: {id: rule} of the previous report, None if it had no security review."""
    if not any('security' in e for e in state.values()):
        return ""
    findings = [f for e in state.values() for f in e.get('security') or []]
    current = {f['id'] for f in findings}
    is_new = lambda f: before is not None and f['id'] not in before
    place = lambda f: (f['addon'], f['file'], f['line'])
    stale = sorted(reviewed.keys() - current)

    def item(f: dict, reason: Optional[str] = None) -> str:
        where = f" · {E(f['where'])}" if f.get('where') else ""
        end = (f'<div class="why">Reviewed: {E(reason)}</div>' if reason is not None else
               f'<button class="copy" data-copy="{E(security.review_entry(f))}">Copy for reviewed.toml</button>')
        tag = '<span class="tag">new</span>' if reason is None and is_new(f) else ""
        return (f'<li class="finding">{tag}<strong>{E(f["addon"])}</strong> · <code>{E(f["file"])}:{f["line"]}</code>'
                f'{where}<div class="why">{E(f["why"])}</div><pre>{E(f["code"])}</pre>{end}</li>')

    folds, total, total_new, total_gone, total_done = [], 0, 0, 0, 0
    for r in security.RULES:
        if r.key in off:
            continue
        mine = [f for f in findings if f['rule'] == r.key]
        to_review = sorted((f for f in mine if f['id'] not in reviewed), key=lambda f: (not is_new(f), *place(f)))
        done = sorted((f for f in mine if f['id'] in reviewed), key=place)
        new = sum(1 for f in to_review if is_new(f))
        gone = sum(1 for i, rule in (before or {}).items() if rule == r.key and i not in current and i not in reviewed)
        total, total_new, total_gone = total + len(to_review), total_new + new, total_gone + gone
        total_done += len(done)
        change = _change(new, gone)
        count = ((f"{len(to_review)} to review" if to_review else "nothing to review") + (f" ({change})" if change else "")
                 + (f" · {len(done)} reviewed" if done else ""))
        body = ("".join(f"<p>{E(' '.join(p.split()))}</p>" for p in r.text.split("\n\n"))
                + f'<p class="meta">Its key: <code>{r.key}</code>. To switch it off, in config.toml: '
                  f'<code>[security] skip = ["{r.key}"]</code></p>')
        if to_review:
            body += f'<ul class="findings">{"".join(item(f) for f in to_review)}</ul>'
        if done:
            body += (f'<details class="reviewed"><summary>Reviewed ({len(done)})</summary><ul class="findings">'
                     + "".join(item(f, reviewed[f['id']]) for f in done) + '</ul></details>')
        folds.append(f'<details class="rule" data-rule="{r.key}"><summary><span class="rname">{E(r.title)}</span>'
                     f'<span class="rkind">{E(r.kind)}</span><span class="rcount">{count}</span></summary>{body}</details>')
    body = ('<p class="meta" style="margin:0 0 10px">Places of your code to look at, found by reading the files: not '
            'proof of a flaw. Click a rule for what it looks for, what it leaves out, and its findings. When a finding '
            'is fine, copy its lines into <code>reviewed.toml</code> (next to <code>config.toml</code>) and say why in '
            '<code>reason</code>: it leaves the list and the chart.</p>' + "".join(folds))
    if stale:
        body += (f'<p class="meta">{len(stale)} line(s) of <code>reviewed.toml</code> match no finding anymore (the code '
                 f'changed or was removed), they can go: {", ".join(f"<code>{E(i)}</code>" for i in stale)}</p>')
    if off:
        body += ('<p class="meta">Switched off in config.toml (<code>[security] skip</code>): '
                 + ", ".join(f"<code>{E(key)}</code>" for key in off) + '</p>')
    change = _change(total_new, total_gone)
    return _part('security', 'Security review', (f"{total} to review" if total else "nothing to review")
                 + (f" ({change})" if change else "") + (f" · {total_done} reviewed" if total_done else ""), body)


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


def _change_html(mutant: dict) -> str:
    """'If <code>move._post()</code> is removed, no test fails.'"""
    short = lambda text: E(text if len(text) <= 160 else text[:159] + "…")
    if mutant.get('op') in REMOVALS:
        return f"If <code>{short(mutant['original'])}</code> is removed, no test fails."
    if mutant.get('op') == "empty return":  # mutants.emptied: no records, 0, []
        return (f"If <code>{short(mutant['original'])}</code> is returned "
                f"{'as 0' if mutant['mutated'] == '0' else 'empty'}, no test fails.")
    return f"If <code>{short(mutant['original'])}</code> becomes <code>{short(mutant['mutated'])}</code>, no test fails."


def mutation_entry(addon: str, mutant: dict) -> str:
    """The lines to copy into reviewed.toml for a change that cannot matter (ASCII: pasted in any editor)."""
    return (f"[[mutation]]\nid = \"{mutant['id']}\"  # {addon}/{mutant['file']}:{mutant['line']} | {mutant['function']} | "
            f"{mutant['op']}\nreason = \"\"\n")


def _mutation(results: dict, reviewed: dict, outdated: Optional[dict] = None) -> str:
    """What 'jsa mutation' found, one fold per addon: its two scores (of the changes its tests reach, of all its
    changes), the changes no test noticed as sentences (those new since its previous run first, tagged), those
    reviewed folded, its scores run after run. `outdated`: the results of addons whose code changed since (the user,
    2026-12-06: kept, not shown, said)."""
    outdated = outdated or {}
    if not results and not outdated:
        return ""
    folds, total, total_new = [], 0, 0
    score = lambda value: "–" if value is None else f"{value}%"
    for addon, result in sorted(results.items()):
        counts = mutation_counts(result)
        survivors = sorted((m for m in result.get('mutants', []) if m.get('status') == 'survived'),
                           key=lambda m: (not m.get('new'), m['file'], m['line']))
        to_review = [m for m in survivors if m['id'] not in reviewed]
        done = [m for m in survivors if m['id'] in reviewed]
        fresh = sum(1 for m in to_review if m.get('new'))
        total, total_new = total + len(to_review), total_new + fresh
        when = E(str(result.get('date', ''))[:16].replace('T', ' '))
        notes = []
        if result.get('browser_tests'):
            notes.append(f"{result['browser_tests']} browser test(s) (tours) not run: what only they check counts as not "
                         "noticed")
        if result.get('left_out'):
            notes.append("left out, failing or flaky without any change: " + ", ".join(f"<code>{E(t)}</code>"
                                                                                       for t in result['left_out']))

        def item(m: dict, reason: Optional[str] = None) -> str:
            end = (f'<div class="why">Reviewed: {E(reason)}</div>' if reason is not None else
                   f'<button class="copy" data-copy="{E(mutation_entry(addon, m))}">Copy for reviewed.toml</button>')
            again = ' · checked by a real install (its code also runs while installing)' if m.get('checked') else ''
            tag = '<span class="tag">new</span>' if m.get('new') and reason is None else ''
            return (f'<li class="finding">{tag}<strong>{E(m["function"])}</strong> · <code>{E(m["file"])}:{m["line"]}</code>'
                    f'{again}<div>{_change_html(m)}</div>{end}</li>')

        body = (f'<p class="meta" style="margin:0 0 6px">{counts["killed"]} change(s) noticed by the tests, '
                f'{counts["survived"]} not noticed, {counts["not reached"]} not reached by any test (the coverage shows '
                f'those) · {result.get("tests", 0)} tests · measured {when}'
                + (f' with Odoo {result["odoo"]}' if result.get('odoo') else '')
                + (f' in {_seconds(result["seconds"])}' if result.get('seconds') else '') + '</p>'
                + "".join(f'<p class="meta" style="margin:0 0 6px">{note}</p>' for note in notes))
        body += (f'<ul class="findings">{"".join(item(m) for m in to_review)}</ul>' if to_review else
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
                                                      f'{name}</span>' for n, name in enumerate(names)) + '</span></p>'
                     + line_chart(f"Scores of {addon}", runs, "%", 100, True, names=names))
        count = ((f"{len(to_review)} not noticed" if to_review else "nothing to review")
                 + (f' (<span class="neg">+{fresh} new</span>)' if fresh else "") + (f" · {len(done)} reviewed" if done else ""))
        folds.append(f'<details class="rule mutated" data-addon="{E(addon)}"><summary><span class="rname">{E(addon)}</span>'
                     f'<span class="rkind">{score(mutation_score(result))} of the changes reached · '
                     f'{score(mutation_score_all(result))} of all</span><span class="rcount">{count}</span></summary>'
                     f'<div class="mbody">{body}</div></details>')
    summary = ((f"{total} change(s) no test notices" if total else "every change the tests reach is noticed")
               + (f' (<span class="neg">+{total_new} new</span>)' if total_new else "") + f" · {len(results)} addon(s)"
               if results else "nothing measured on today's code") + (f" · {len(outdated)} out of date" if outdated else "")
    names = sorted(outdated)
    late = (f'<p class="meta">Out of date, not shown: {", ".join(f"<code>{E(n)}</code>" for n in names)}: their code '
            f'changed since <code>jsa mutation</code> measured it. Their results are kept, shown again once measured '
            f'again (<code>jsa mutation {E(" ".join(names))}</code>) or when the code is back (the branch they were '
            f'measured on).</p>') if outdated else ""
    # the [[mutation]] lines of reviewed.toml whose change no test misses anymore (the user's request 2026-12-06, like
    # the security review): its code changed or was removed (a new id), a test notices it now, its addon not measured
    missed = {m['id'] for result in [*results.values(), *outdated.values()] for m in result.get('mutants', [])
              if m.get('status') == 'survived'}
    stale = sorted(reviewed.keys() - missed)
    tail = (f'<p class="meta">{len(stale)} <code>[[mutation]]</code> line(s) of <code>reviewed.toml</code> match no change '
            f'the tests miss anymore (the code changed or was removed, or a test notices it now), they can go: '
            + ", ".join(f"<code>{E(i)}</code>" for i in stale) + '</p>') if stale else ""
    return _part('mutation', 'Mutation testing: untested behaviour', summary,
                 MUTATION_SCORES + _how_mutants() + late + "".join(folds) + tail)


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

DB_CSS = """
.why2{color:var(--ink2);font-size:13px;margin:2px 0 6px 22px}
table.items{margin:0 0 8px 22px;width:calc(100% - 22px)}table.items td{vertical-align:top}
table.items pre{margin:4px 0 0;font-size:12px;white-space:pre-wrap;background:var(--hover);padding:6px;border-radius:6px;max-height:16em;overflow:auto}
.dbkind.code .rname{color:var(--critical)}.src{color:var(--muted);font-size:12px}
.explorer .bar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0 0 10px}
.explorer .bar label{font-size:13px;color:var(--ink2)}.explorer .bar input[type=search]{min-width:220px}
.explorer .bar input::-webkit-calendar-picker-indicator{display:none!important}
.gfind{margin:0 0 12px;padding-left:20px}.gfind li{margin:3px 0}.gfind .k{font-weight:600;margin-right:6px}
.k.risk,.k.noeffect{color:var(--critical)}.k.dup{color:#8a6d00}.k.unused{color:var(--muted)}.k.db{color:#b35c00}
.split{display:grid;grid-template-columns:minmax(0,3fr) minmax(320px,2fr);gap:14px;align-items:start}
.split.alone{grid-template-columns:1fr}@media (max-width:900px){.split{grid-template-columns:1fr}}
.gbox{background:#fcfcfb;border:1px solid var(--border);border-radius:8px;overflow:auto;max-height:72vh;padding:6px}
.gbox svg{display:block;width:100%;height:auto}
.gg .node path,.gg .node polygon{fill:#f0efec;stroke:#c3c2b7;cursor:pointer}.gg .node text{fill:#33322f;cursor:pointer}
.gg .node.code path,.gg .node.code polygon{fill:#dbe8fb;stroke:#2f6fce}
.gg .node.db path,.gg .node.db polygon{fill:#fde4cc;stroke:#c2610c;stroke-dasharray:4 2}
.gg .edge path{stroke:#898781}.gg .edge polygon{fill:#898781;stroke:#898781}
.gg .edge.dup path{stroke-dasharray:3 3;stroke:#c9a400}.gg .edge.risk path{stroke:#b3261e;stroke-width:2}
.gg .edge.risk polygon{fill:#b3261e;stroke:#b3261e}
.gg.focus .node:not(.on):not(.near),.gg.focus .edge:not(.on){opacity:.15}
.gg .node.on path,.gg .node.on polygon{stroke-width:3}.gg .node.near{opacity:.55}
.panel{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:12px 14px;font-size:14px}
.panel h3{margin:0 0 4px;font-size:16px}
.panel h4{margin:12px 0 4px;font-size:13px;color:var(--ink2);text-transform:uppercase;letter-spacing:.03em}
.panel table{width:100%;font-size:13px}.panel td,.panel th{padding:4px 6px}
.panel .crud{font-family:ui-monospace,Consolas,monospace;white-space:nowrap}.panel td.gname{white-space:nowrap}
.panel td.src{overflow-wrap:anywhere}.panel .yes{color:var(--good);font-weight:600}.panel .no{color:var(--muted)}
.panel .chain{font-size:12px;color:var(--ink2)}
.panel button.link,.cands button.link{border:0;background:none;padding:0;color:var(--accent);cursor:pointer;font:inherit;text-decoration:underline}
.cands button.link{margin-right:10px}
.pill{display:inline-block;border-radius:9px;padding:0 7px;font-size:11px;margin-left:4px;color:#33322f}
.pill.std{background:#f0efec}.pill.code{background:#dbe8fb}.pill.db{background:#fde4cc}
.rwcd button{font-family:ui-monospace,Consolas,monospace;padding:1px 7px;margin-right:3px}
.rwcd button.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.legend2{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--ink2);margin:8px 0 0}
.legend2 i{display:inline-block;width:14px;height:10px;border-radius:3px;margin-right:4px;vertical-align:-1px;border:1px solid}
"""

# the explorer of the groups: a model, a user, a group clicked (again: let go); wrapped in a function, the report's
# own script already has its names (D...)
DB_JS = r"""
(() => {
const D = JSON.parse(document.getElementById('gdata').textContent);
const G = D.groups, U = D.users, NAME = k => G[k][0], ORIGIN = k => G[k][1];
const svg = document.querySelector('#dbgroups .gbox svg'), panel = document.getElementById('gpanel');
const nodes = {}, edges = [];
let whole = '', frame = null;
if (svg) {
  svg.classList.add('gg'); svg.removeAttribute('height');
  whole = svg.getAttribute('viewBox'); frame = svg.querySelector('g.graph').transform.baseVal.consolidate().matrix;
  svg.querySelectorAll('g.node').forEach(n => { nodes[n.querySelector('title').textContent] = n; });
  svg.querySelectorAll('g.edge').forEach(e => { const [a, b] = e.querySelector('title').textContent.split('->'); edges.push({e, a, b}); });
}
const cache = {};
const closure = k => { if (cache[k]) return cache[k]; const seen = new Set([k]), todo = [k];
  while (todo.length) for (const i of (G[todo.pop()] || [0, 0, []])[2]) if (!seen.has(i)) { seen.add(i); todo.push(i); }
  return cache[k] = seen; };
const impliedBy = k => Object.keys(G).filter(o => G[o][2].includes(k));
const userGroups = u => { const all = new Set(); U[u][1].forEach(g => closure(g).forEach(x => all.add(x))); return all; };
const usersOf = k => Object.keys(U).filter(u => userGroups(u).has(k));
const givenTo = k => Object.keys(U).filter(u => U[u][1].includes(k));
const rowsFor = groups => D.access.filter(a => a[1] === null || groups.has(a[1]));
const perms = rows => 'rwcd'.split('').map(p => rows.some(r => r[2].includes(p)) ? p.toUpperCase() : '·').join('');
const pathTo = (u, target) => {  // the chain of groups from one the user was given to the target
  for (const start of U[u][1]) { const prev = {[start]: null}, todo = [start];
    while (todo.length) { const k = todo.shift(); if (k === target) { const c = []; for (let x = k; x; x = prev[x]) c.unshift(x); return c; }
      for (const i of G[k][2]) if (!(i in prev)) { prev[i] = k; todo.push(i); } } }
  return null; };
const norm = t => t.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
const esc = t => String(t).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const LABEL = {std: 'standard', code: 'your addons', db: 'database only'};
const pill = o => `<span class="pill ${o}">${LABEL[o]}</span>`;
const glink = k => `<button class="link" data-g="${esc(k)}">${esc(NAME(k))}</button>`;
const state = {model: '', user: '', group: '', want: new Set(), cands: null};
const fModel = document.getElementById('gmodel'), fUser = document.getElementById('guser'), fZoom = document.getElementById('gzoom');

function zoom(keys) {  // centred on the groups concerned, never bigger than the natural size
  if (!svg) return;
  if (!fZoom.checked || !keys.size) return svg.setAttribute('viewBox', whole);
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  keys.forEach(k => { if (!nodes[k]) return; const b = nodes[k].getBBox();
    [[b.x, b.y], [b.x + b.width, b.y + b.height]].forEach(([x, y]) => {
      const X = frame.a * x + frame.c * y + frame.e, Y = frame.b * x + frame.d * y + frame.f;
      x0 = Math.min(x0, X); y0 = Math.min(y0, Y); x1 = Math.max(x1, X); y1 = Math.max(y1, Y); }); });
  if (x0 === Infinity) return svg.setAttribute('viewBox', whole);
  const [, , W0, H0] = whole.split(/[ ,]+/).map(Number), minW = Math.min(W0, svg.parentNode.clientWidth || W0), pad = 30;
  const w = Math.max(x1 - x0 + 2 * pad, minW), h = Math.max(y1 - y0 + 2 * pad, Math.min(H0, minW * 0.4));
  svg.setAttribute('viewBox', `${(x0 + x1 - w) / 2} ${(y0 + y1 - h) / 2} ${w} ${h}`);
}
function highlight(on, near = new Set()) {
  if (!svg) return;
  svg.classList.toggle('focus', on.size + near.size > 0);
  Object.entries(nodes).forEach(([k, n]) => { n.classList.toggle('on', on.has(k)); n.classList.toggle('near', near.has(k) && !on.has(k)); });
  edges.forEach(x => x.e.classList.toggle('on', (on.has(x.a) || near.has(x.a)) && (on.has(x.b) || near.has(x.b))));
  zoom(new Set([...on, ...near]));
}
const rulesHtml = rules => rules.length ? rules.map(r => `<div><code>${esc(r[2])}</code> <span class="src">${r[1].length ? r[1].map(NAME).map(esc).join(', ') : 'every user'} · ${esc(r[3])}</span></div>`).join('') : '<span class="no">none</span>';
const which = (m, groups) => {  // Odoo: the rules for every user all apply (AND); one of the user's group rules is enough (OR)
  const glob = D.rules.filter(r => r[0] === m && !r[1].length), mine = D.rules.filter(r => r[0] === m && r[1].some(g => groups.has(g)));
  return `<h4>Which records of ${esc(m)} (record rules)</h4>${glob.length ? `<div>All of: ${glob.map(r => `<code>${esc(r[2])}</code>`).join(' and ')}</div>` : ''}
    ${mine.length ? `<div>${glob.length ? 'and one' : 'One'} of: ${mine.map(r => `<code>${esc(r[2])}</code> <span class="src">(${r[1].filter(g => groups.has(g)).map(NAME).map(esc).join(', ')})</span>`).join(' <b>or</b> ')}</div>` : ''}
    ${!glob.length && !mine.length ? '<span class="no">no rule: every record</span>' : ''}`; };

function showGroup(k) {
  const all = rowsFor(closure(k)), direct = givenTo(k), through = usersOf(k).filter(u => !direct.includes(u));
  const models = state.model ? [state.model] : [...new Set(all.map(a => a[0]))].sort();
  const rights = models.map(m => { const rows = all.filter(a => a[0] === m), mine = rows.filter(a => a[1] === k), crud = perms(rows);
    if ([...state.want].some(p => !crud.includes(p))) return '';
    const via = [...new Set(rows.filter(a => a[1] !== k).map(a => a[1] === null ? 'every user' : NAME(a[1])))];
    return `<tr><td>${esc(m)}</td><td class="crud">${crud}</td><td class="src">${mine.length ? 'its own' : ''}${mine.length && via.length ? ', ' : ''}${via.length ? 'via ' + via.map(esc).join(', ') : ''}</td></tr>`; }).join('');
  const filter = state.model ? '' : `<div class="rwcd" style="margin:0 0 4px">Only the models it can: ${'RWCD'.split('').map(p => `<button type="button" data-p="${p}" class="${state.want.has(p) ? 'on' : ''}" title="${{R: 'read', W: 'write', C: 'create', D: 'delete'}[p]}">${p}</button>`).join('')}</div>`;
  const where = k.startsWith('db:') ? 'no XML id: made by hand' : esc(k) + (ORIGIN(k) === 'db' ? ' (made in the database)' : '');
  panel.innerHTML = `<h3>${esc(NAME(k))} ${pill(ORIGIN(k))}</h3><div class="src">${where}</div>
    <h4>Implies</h4>${G[k][2].map(glink).join(', ') || '<span class="no">nothing</span>'}
    <h4>Implied by</h4>${impliedBy(k).map(glink).join(', ') || '<span class="no">no group</span>'}
    <h4>Users (${direct.length} given it, ${through.length} through another group)</h4>${direct.map(u => esc(U[u][0])).join(', ') || '<span class="no">none given it directly</span>'}
    ${through.length ? `<div class="src">through another group: ${through.map(u => esc(U[u][0])).join(', ')}</div>` : ''}
    <h4>Menus</h4>${D.menus[k] ? D.menus[k] + ' menu(s) only for it' : '<span class="no">none only for it</span>'}
    <h4>Access rights${state.model ? ' on ' + esc(state.model) : ''} (with what it implies)</h4>${filter}
    ${rights ? `<table><tr><th>Model</th><th>RWCD</th><th>From</th></tr>${rights}</table>` : '<span class="no">none</span>'}
    ${state.model ? which(state.model, closure(k)) : `<h4>Record rules</h4>${rulesHtml(D.rules.filter(r => r[1].some(g => closure(k).has(g))))}`}`;
  highlight(new Set([k]), new Set([...G[k][2], ...impliedBy(k)]));
}

function showModel(m) {
  const rows = D.access.filter(a => a[0] === m), sources = [...new Set(rows.map(a => a[1]).filter(k => k))];
  const inheriting = Object.keys(G).filter(k => !sources.includes(k) && rows.some(a => a[1] !== null && closure(k).has(a[1])));
  const line = k => `<tr><td class="gname">${glink(k)} ${pill(ORIGIN(k))}</td><td class="crud">${perms(rowsFor(closure(k)).filter(a => a[0] === m))}</td><td>${givenTo(k).length}</td></tr>`;
  const table = keys => keys.length ? `<table><tr><th>Group</th><th>RWCD</th><th title="Users given this group directly">Users</th></tr>${keys.map(line).join('')}</table>` : '<span class="no">none</span>';
  const everyone = rows.filter(a => a[1] === null);
  panel.innerHTML = `<h3>${esc(m)}</h3>
    ${everyone.length ? `<div>Every user: <span class="crud">${perms(everyone)}</span></div>` : ''}
    <h4>Groups with an access right of their own (${sources.length})</h4>${table(sources)}
    <h4>Groups that get it through the groups they imply (${inheriting.length})</h4>${table(inheriting)}`;
  highlight(new Set(sources), new Set(inheriting));
}

function showUser(u) {
  const all = userGroups(u), given = U[u][1];
  let html = `<h3>${esc(U[u][0])}</h3><h4>Groups given</h4>${given.map(k => glink(k) + pill(ORIGIN(k))).join('<br>') || '<span class="no">none</span>'}
    <h4>And through them (${all.size - given.length})</h4>${[...all].filter(k => !given.includes(k)).map(glink).join(', ')}`;
  if (state.model) {  // why can (not) this user read, write... this model
    const m = state.model, rows = rowsFor(all).filter(a => a[0] === m);
    html += `<h4>On ${esc(m)}</h4><table>` + ['read', 'write', 'create', 'delete'].map(p => {
      const ok = rows.filter(a => a[2].includes(p[0]));
      const why = ok.map(a => a[1] === null ? `every user (${esc(a[3])})` : (pathTo(u, a[1]) || []).map(NAME).map(esc).join(' → ') + ` <span class="src">(${esc(a[3])})</span>`);
      return `<tr><td>${p}</td><td class="${ok.length ? 'yes' : 'no'}">${ok.length ? 'yes' : 'no'}</td><td class="chain">${why.join('<br>')}</td></tr>`; }).join('') + '</table>' + which(m, all);
  }
  panel.innerHTML = html;
  highlight(new Set(given), all);
}

function find(text, items, label) {  // exact, else the only one containing the text (case and accents aside)
  const t = norm(text); if (!t) return {key: '', cands: null};
  const exact = items.find(([k, n]) => norm(n) === t); if (exact) return {key: exact[0], cands: null};
  const found = items.filter(([k, n]) => norm(n).includes(t));
  return found.length === 1 ? {key: found[0][0], cands: null} : {key: '', cands: {label, found: found.slice(0, 50), more: Math.max(0, found.length - 50)}};
}
function refresh() {  // a search matching several names first: the list to pick from
  if (state.cands) { const {label, found, more} = state.cands;
    panel.innerHTML = found.length ? `<p>${found.length + more} ${label}s match${more ? ' (the first 50)' : ''}:</p><div class="cands">${found.map(([k, n]) => `<button class="link" data-${label[0]}="${esc(k)}">${esc(n)}</button>`).join('')}</div>` : `<p class="no">No ${label} matches.</p>`;
    highlight(new Set()); }
  else if (state.user) showUser(state.user);
  else if (state.group) showGroup(state.group);
  else if (state.model) showModel(state.model);
  else { panel.innerHTML = '<p class="no">Type a model or a user above, or click a group.</p>'; highlight(new Set()); }
}
const onModel = () => { const r = find(fModel.value, D.models.map(m => [m, m]), 'model'); state.model = r.key; state.cands = r.cands; refresh(); };
const onUser = () => { const r = find(fUser.value, Object.entries(U).map(([k, v]) => [k, v[0]]), 'user'); state.user = r.key; state.cands = r.cands; refresh(); };
fModel.addEventListener('input', onModel); fUser.addEventListener('input', onUser); fZoom.addEventListener('change', refresh);
document.getElementById('gclear').addEventListener('click', () => { fModel.value = fUser.value = ''; Object.assign(state, {model: '', user: '', group: '', cands: null}); state.want.clear(); refresh(); });
document.getElementById('dbgroups').addEventListener('click', e => {
  const p = e.target.closest('.rwcd button'); if (p) { state.want.has(p.dataset.p) ? state.want.delete(p.dataset.p) : state.want.add(p.dataset.p); return refresh(); }
  const m = e.target.closest('button.link[data-m]'); if (m) { fModel.value = m.dataset.m; return onModel(); }
  const u = e.target.closest('button.link[data-u]'); if (u) { fUser.value = U[u.dataset.u][0]; return onUser(); }
  const n = e.target.closest('.gbox g.node'), b = e.target.closest('button.link[data-g]');
  const k = n ? n.querySelector('title').textContent : b ? b.dataset.g : null;
  if (k) { state.group = state.group === k && n ? '' : k; state.user = ''; fUser.value = ''; state.cands = null; return refresh(); }
  if (e.target.closest('.gbox') && state.group) { state.group = ''; refresh(); }  // a click beside the groups lets it go
});
refresh();
})();
"""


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
    summary = (f"{len(items) - differ} thing(s) not in the code" if len(items) > differ else "everything comes from the code") + (
        f' (<span class="neg">+{new} new</span> since its previous scan)' if new else "") + (
        f" · {code} holding Python code" if code else "") + (f" · {studio} made with Studio" if studio else "") + (
        f" · {differ} record(s) of the modules differ from the code" if differ else "")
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
                 f"{count} enterprise module(s) installed · {len(ent['needed'])} needed by modules that are not enterprise", body)


def _group_finding(found: list, groups: dict) -> str:
    n = lambda k: f"<b>{E(groups[k][0])}</b>"
    kind = found[0]
    if kind == "risk":
        can = "change every setting, users and access rights included" if found[2] == "base.group_system" else "manage users and access rights"
        today = f"{found[3]} user(s) today" if found[3] else "nobody has it today"
        text = f"{n(found[1])} implies {n(found[2])}: whoever is given it can {can} ({today})."
    elif kind == "dup":
        text = f"{n(found[1])} → {n(found[2])} is a duplicate link: it already comes through {n(found[3])}."
    elif kind == "noeffect":
        _, rule, model, group, through = found
        also = "also has" if group == through else f"also gets {n(through)}, which has"
        text = (f"The record rule <b>{E(rule)}</b> never restricts anything on <code>{E(model)}</code>: {n(group)} {also} "
                f"a rule letting every record through (one of a user's group rules is enough for Odoo).")
    elif kind == "unused":
        text = f"{n(found[1])}: no user, no access right, no record rule, no menu: unused."
    else:
        text = (f"{len(found[1])} group(s) exist only in the database (made by hand or exported, not in any addon): "
                + ", ".join(E(groups[k][0]) for k in found[1]) + ".")
    label = {"risk": "Risk", "dup": "Duplicate", "noeffect": "No effect", "unused": "Unused", "db": "Not in code"}[kind]
    return f'<li><span class="k {kind}">{label}</span>{text}</li>'


def _db_groups(scan: dict, svg: Optional[str]) -> str:
    """The groups and access rights of the database: what looks wrong, then the explorer (a model, a user, a group)."""
    data = scan['groups']
    groups, users = data['groups'], data['users']
    order = {"risk": 0, "noeffect": 1, "dup": 2, "unused": 3, "db": 4}
    finds = "".join(_group_finding(f, groups) for f in sorted(data['findings'], key=lambda f: order[f[0]]))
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
    summary = (f"{len(groups)} groups ({mine} of your addons, {made} only in the database) · {len(users)} internal users"
               + (f" · {len(data['findings'])} thing(s) to look at" if data['findings'] else ""))
    return _part('dbgroups', f'Database {scan["db"]}: groups and access', summary,
                 f'<p class="meta" style="margin:0 0 10px">Scanned {_db_when(scan)}: the active internal users.</p>' + body)


def _database(scan: Optional[dict], svg: Optional[str]) -> str:
    return (_db_not_in_code(scan) + _db_enterprise(scan) + _db_groups(scan, svg)) if scan else ""



def _seconds(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m{seconds % 60:02d}s"


def _graph(graphs: dict, mutation: bool = False) -> str:
    """mutation: results of jsa mutation exist: the addons can be colored by their mutation score instead of their
    coverage (the user's request 2026-11-27: the same colors, of all the changes; the coverage stays the default)."""
    if not graphs.get('custom'):
        return ('<section><h2>Dependency graph</h2><span class="meta">Not drawn: graphviz is not installed '
                '(<code>sudo apt install graphviz</code>, then run the command again).</span></section>')
    return ('<section><h2>Dependency graph</h2><div class="controls">'
            '<label><input type="checkbox" id="std"> Show standard modules</label>'
            '<label title="A link A → C is a duplicate when the graph already shows another path, e.g. A → B → C">'
            '<input type="checkbox" id="dup"> Show duplicate links<span id="dupcount"></span></label>'
            + ('<label>Color by <select id="colorby"><option value="color" data-name="Coverage" data-none="not measured">'
               'coverage</option><option value="mutation" data-name="Mutation score (of all the changes)" '
               'data-none="not run by jsa mutation">mutation score</option></select></label>' if mutation else '') +
            '<input type="search" id="gsearch" placeholder="Find an addon" aria-label="Find an addon in the graph">'
            '<button data-zoom="0.8" aria-label="Zoom out">−</button><button data-zoom="1.25" aria-label="Zoom in">+</button>'
            '<button data-zoom="0">Fit</button><button id="download">Download image</button>'
            '<span class="meta" style="margin:0">An arrow goes from an addon to what it depends on. Click an addon to isolate its links.</span></div>'
            + "".join(f'<div class="depgraph" id="graph-{key.replace("_", "-")}">{graphs.get(key) or ""}</div>'
                      for key in ('custom', 'all', 'custom_dup', 'all_dup')) +
            '<div class="legend"><span><span id="colorname">Coverage</span> 0%<span class="grad"></span>100%</span>'
            '<span><i style="background:#fcfcfb;border-style:dashed"></i><span id="colornone">not measured</span></span>'
            '<span><i style="background:#fcfcfb;border:3px solid #d03b3b"></i>✖ not installable</span>'
            '<span><i class="dot">!</i>failing tests</span>'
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
    ('loc', "Lines of code", "", False),
    ('tests', "Tests", "", False),
    ('failed', "Failed tests", "", True),
    ('security', "Security findings to review", "", False),
    ('not_installable', "Not installable addons", "", True),
    ('no_tests', "Addons without tests", "", False),
    ('addons', "Addons", "", False),
    ('enterprise', "Enterprise dependencies", "", False),
)
TRENDS_OPEN = ('coverage', 'loc')  # unfolded at first, unless [report] trends_open of config.toml says otherwise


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
                   value_of, custom: bool = False, detail=None, names: tuple = ()) -> str:
    """One chart in its foldable section, titled with its last value. The runs are in the order of their code_date.
    Drawn twice: zoomed on its values (shown) and from 0 (class 'full'), a button swaps them (class 'from0' on the
    section, see JS). custom: a chart said to come later when no run recorded it yet (a measure of config.toml, the
    security review; the other charts are left out). detail: more about a run for the tooltip of its point.
    names: the lines of a chart measured both ways (LINES): value_of gives a tuple, one value per line."""
    has = (lambda v: any(x is not None for x in v)) if names else (lambda v: v is not None)
    points = [(r, value_of(r)) for r in runs if has(value_of(r))]
    head = f'<details class="trend" data-chart="{key}"{" open" if is_open else ""}><summary><span class="tname">{E(title)}</span>'
    if not points:
        return (head + '<span class="tnow">–</span><span class="tnote">counted on the recorded commits by the next jsa backfill</span>'
                       '</summary></details>') if custom else ""
    label = lambda r: str(r.get('code_date') or r.get('date', ''))[:16].replace('T', ' ')
    if names:  # the last value of each line: per module in the title, whole next to it
        last = [next((v[n] for _, v in reversed(points) if v[n] is not None), None) for n in range(len(names))]
        head += (f'<span class="tnow">{"–" if last[0] is None else f"{number(last[0])}{unit}"}</span>'
                 + "".join(f'<span class="tnote">{E(name)} {number(v)}{unit}</span>'
                           for name, v in zip(names[1:], last[1:]) if v is not None))
    else:
        head += f'<span class="tnow">{number(points[-1][1])}{unit}</span>'
    if len(points) == 1:
        return head + f'<span class="tnote">one run so far ({E(label(points[0][0]))})</span></summary></details>'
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
    measures last) and trends_open (unfolded at first: by default coverage and lines of code). The unfolded charts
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
        return _part('trends', 'Trend of the recorded commits',
                     (f"{count} commit recorded" if count else "no commit recorded yet") + elsewhere,
                     f'<p class="meta" style="margin:0">{how} Two recorded commits make a trend.</p>')
    builtin = {key: (title, unit, both) for key, title, unit, both in TREND_CHARTS}

    def section(name: str) -> str:
        if name == 'security':
            title, unit, _ = builtin[name]
            return _trend_section(name, title, unit, name in unfolded, runs, events,
                                  lambda r: open_findings(r, reviewed, off), custom=True,
                                  detail=lambda r: _findings_detail(r, reviewed, off))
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
    facts = [f"{count} commits recorded, from {day(runs[0])} to {day(last)}{elsewhere}"]
    if last.get('coverage') is not None:
        facts.append(f"coverage {number(last['coverage'])}%" + (f" (whole {number(last['coverage_whole'])}%)"
                                                               if last.get('coverage_whole') is not None else ""))
    if last.get('loc') is not None:
        facts.append(f"{last['loc']:,} lines of code")
    return _part('trends', 'Trend of the recorded commits', " · ".join(facts), "".join(section(name) for name in shown_charts)
            + f'<p class="meta" style="margin:8px 0 0">One point per recorded commit of this branch, at its date, every '
            'Odoo version together (a dashed line where it changes). Two lines for what is measured both ways: '
            '<strong>per module</strong> (each addon alone with its dependencies, its own tests) and <strong>whole</strong> '
            '(all the addons installed and tested together, like production). Click a title to fold or unfold its chart. '
            f'Each chart is zoomed on its values: "Axis from 0" draws it from 0. {how} To forget a commit, take it out of '
            '<code>backfill.toml</code>.</p>')


def render(state: dict, summary: dict, old_summary: Optional[dict], diff: Optional[dict], old_date: Optional[str],
           runs: list[dict], events: list[dict], graphs: dict, meta: dict) -> str:
    """`runs`: the commits recorded by jsa backfill in the branch of the code, `events` those of backfill.toml."""
    measured = lambda e: isinstance(e.get('coverage'), int) and e['coverage'] >= 0
    enterprise = report.enterprise_dependencies(state)
    mutation = meta.get('mutation') or {}
    score = lambda name: mutation_score_all(mutation[name]) if name in mutation else None
    data = {'addons': {name: {'status': report.status(e), 'color': coverage_color(e['coverage']) if measured(e) else None,
                              'mutation': None if score(name) is None else coverage_color(score(name)),
                              'tip': _tip(e, mutation.get(name))} for name, e in state.items()},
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
    if meta.get('measured'):
        how = (f"coverage measured per module and whole with profile <strong>{E(str(meta['profile']))}</strong>")
    elif summary['measured']:
        how = "coverage not measured in this run: results of the last measure shown for the unchanged addons"
    else:
        how = "coverage not measured (run with <code>-c -p &lt;profile&gt;</code>)"
    # what is new since the report compared with: security findings (by rule) and their number gone; the changes no
    # test notices, new since the previous 'jsa mutation' of their addon
    reviewed, before, off = meta.get('reviewed') or {}, meta.get('security_before'), meta.get('security_off') or []
    titles = {r.key: r.title for r in security.RULES}
    current = {f['id'] for e in state.values() for f in e.get('security') or []}
    fresh_findings = Counter(titles.get(f['rule'], f['rule']) for e in state.values() for f in e.get('security') or []
                             if before is not None and f['id'] not in before and f['id'] not in reviewed)
    gone_findings = sum(1 for i, rule in (before or {}).items() if i not in current and i not in reviewed and rule not in off)
    survivors = {addon: n for addon, result in (meta.get('mutation') or {}).items()
                 if (n := sum(1 for m in result.get('mutants', []) if m.get('status') == 'survived' and m.get('new')
                              and m['id'] not in (meta.get('reviewed_changes') or {})))}
    return "".join([
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>Codebase report</title><style>{CSS}{DB_CSS if meta.get("database") else ""}</style><style id="graph-css">{GRAPH_CSS}</style></head><body><main>',
        f'<h1>Codebase report</h1><p class="meta">Generated {E(when)} · {how}</p>{where}',
        _tiles(summary, old_summary, earlier),
        _attention(state, summary, old_summary, diff, old_date, meta.get('standard_tests'),
                   (dict(fresh_findings), gone_findings), survivors, meta.get('database')),
        _trend(runs, events, meta.get('measures') or [], meta.get('trends'), reviewed, off, meta.get('hidden_runs') or 0),
        _security(state, reviewed, before, off),
        _mutation(meta.get('mutation') or {}, meta.get('reviewed_changes') or {}, meta.get('mutation_outdated') or {}),
        _enterprise(enterprise, dict((diff or {}).get('enterprise_added', []))), _standard(meta.get('standard_tests')),
        _database(meta.get('database'), graphs.get('groups')),
        _table(state, enterprise, reviewed, meta.get('mutation'), diff, before), _graph(graphs, bool(meta.get('mutation'))),
        '<footer>Files next to this report: <code>state.json</code> (last results, reused for unchanged addons), '
        '<code>runs/</code> (one file per commit recorded by <code>jsa backfill</code>: the trend), '
        '<code>coverage_odoo.log</code> (full Odoo log of the last measure).</footer>',
        '</main><script type="application/json" id="data">', json.dumps(data).replace("</", "<\\/"), '</script>',
        f'<script>{JS}</script>' + (f'<script>{DB_JS}</script>' if meta.get('database') else '') + '</body></html>',
    ])
