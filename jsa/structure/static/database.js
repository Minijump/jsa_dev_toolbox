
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
    <h4>Menus</h4>${D.menus[k] ? D.menus[k] + (D.menus[k] === 1 ? ' menu' : ' menus') + ' only for it' : '<span class="no">none only for it</span>'}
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
