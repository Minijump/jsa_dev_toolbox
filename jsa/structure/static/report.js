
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
    const counted = {enterprise: 'ent', survivors: 'survivors', security: 'security'}[only.value];
    const match = counted ? b.dataset[counted] > 0 : (!only.value || b.dataset.status === only.value);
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
    painted.push([g, shape, a]);  // filled by its coverage, or its mutation score: red -> green (see paint)
    if (a.status === 'not_installable') text.textContent = '✖ ' + text.textContent;
    if (a.status === 'failing') {  // a flag on the addon, its color still shows the measure chosen
      const flag = document.createElementNS(SVG, 'g'), dot = document.createElementNS(SVG, 'circle'), mark = document.createElementNS(SVG, 'text');
      const x = +shape.getAttribute('cx') + shape.getAttribute('rx') * 0.72, y = +shape.getAttribute('cy') - shape.getAttribute('ry') * 0.72;
      flag.setAttribute('class', 'flag');
      dot.setAttribute('cx', x); dot.setAttribute('cy', y); dot.setAttribute('r', 8);
      mark.setAttribute('x', x); mark.setAttribute('y', y + 4); mark.setAttribute('text-anchor', 'middle'); mark.textContent = '!';
      flag.append(dot, mark); g.append(flag);
    }
    if (a.older.color || a.older.mutation) {  // on the other side: measured before a change in an addon it depends on
      const flag = document.createElementNS(SVG, 'g'), dot = document.createElementNS(SVG, 'circle'), mark = document.createElementNS(SVG, 'text');
      const x = +shape.getAttribute('cx') - shape.getAttribute('rx') * 0.72, y = +shape.getAttribute('cy') - shape.getAttribute('ry') * 0.72;
      flag.setAttribute('class', 'flag old');
      dot.setAttribute('cx', x); dot.setAttribute('cy', y); dot.setAttribute('r', 8);
      mark.setAttribute('x', x); mark.setAttribute('y', y + 4); mark.setAttribute('text-anchor', 'middle'); mark.textContent = '≈';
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
// no value for the measure chosen: blank, a dashed border (a not installable addon keeps its red border)
const paint = by => painted.forEach(([g, shape, a]) => {
  shape.style.fill = a[by] || '';
  g.classList.toggle('blank', !a[by] && a.status !== 'not_installable');
  const old = g.querySelector('.flag.old');
  if (old) old.style.display = a.older[by] ? '' : 'none';
});
paint('color');
// ----- the findings of the security review and jsa mutation (in the lines of the table): the lines to copy into reviewed.toml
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
// ----- a link to a part of the page (#security, #rule-csrf_off, #addon-x-mutation) opens what holds it: the folded
// sections, the line of the addon in the table (shown again if a filter hid it)
const openPart = id => {
  const target = id && document.getElementById(id);
  for (let n = target; n; n = n.parentElement) {
    if (n.tagName === 'DETAILS') n.open = true;
    if (n.matches('tbody.addon')) { n.classList.add('open'); n.style.display = ''; }
  }
  return target;
};
document.addEventListener('click', e => { const a = e.target.closest('a[href^="#"]'); if (a) openPart(a.getAttribute('href').slice(1)); });
window.addEventListener('hashchange', () => openPart(location.hash.slice(1)));
{ const target = openPart(decodeURIComponent(location.hash.slice(1))); if (target) target.scrollIntoView(); }
// ----- the pop-up telling how the mutation scores are computed (one for the page); a click beside it closes it
document.addEventListener('click', e => {
  const btn = e.target.closest('[data-dialog]'), dialog = btn && document.getElementById(btn.dataset.dialog);
  if (dialog) dialog.showModal();
});
document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('click', e => {
  const r = dialog.getBoundingClientRect();
  if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close();
}));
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
