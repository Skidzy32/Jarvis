// maps.js -- the galaxy's controls (sources, look, glow, labels, find, legend,
// systems) and the read-only side of the one Jarvis galaxy. Loaded after
// galaxy.js and galaxy-cinematic.js. Your notes keep their own clicks, menu and
// panel (index.html); nodes from other sources (code and documents, from
// graphify-data/ via /graphify/*) are read-only: no note operation (rename,
// link, file, delete) ever applies to them.
(function maps() {
  if (typeof VIEW === 'undefined') return;
  const $ = id => document.getElementById(id);
  const CIN = window.GALAXY_CINEMATIC || null;
  const keyOf = n => CLUSTERS.key.get(n.id);
  const planetOf = k => (k && k[0] === 'p') ? CLUSTERS.byId.get(keyId(k)) : null;
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const EXTRA = typeof EXTRA_SOURCES !== 'undefined' ? EXTRA_SOURCES : [];

  // ---------- the map's furniture ----------
  const add = html => { const t = document.createElement('template'); t.innerHTML = html.trim(); return document.body.appendChild(t.content.firstChild); };
  add(`<div id="map-bar">
    <div class="row">
      <button class="map-chip" id="map-refresh" title="Re-read the shown sources' graph.json (after Graphify ran again)">↻ REFRESH</button>
      <button class="map-chip" id="map-reset" title="Back to the whole galaxy (Home)">⟲ GALAXY</button>
    </div>
    <div class="row">
      <input id="map-find" type="search" placeholder="Find in the galaxy…" autocomplete="off" spellcheck="false" list="map-names">
      <datalist id="map-names"></datalist>
      <select id="map-look" title="Look" autocomplete="off"><option value="cinematic">Cinematic</option><option value="classic">Classic</option></select>
      <select id="map-quality" title="Glow (steps down by itself if the frame rate drops)" autocomplete="off">
        <option value="off">Glow: off</option><option value="soft">Glow: soft</option><option value="rich">Glow: rich</option>
      </select>
      <select id="map-unnamed" title="Smaller systems whose name shows only when pointed at: shown or hidden in the galaxy view (display only; the map is unchanged)" autocomplete="off">
        <option value="show">Unlabelled: shown</option><option value="hide">Unlabelled: hidden</option>
      </select>
    </div>
    <div id="map-note"></div>
  </div>`);
  add(`<div id="map-sources" class="map-glass"></div>`);
  add(`<div id="map-legend" class="map-glass"></div>`);
  add(`<div id="map-panel" class="map-glass"></div>`);
  add(`<div id="map-system" class="map-glass"><button class="map-chip" id="map-leave">◂ GALAXY</button>
    <span class="map-dot" id="map-sys-dot"></span><span class="name" id="map-sys-name"></span><span class="meta" id="map-sys-meta"></span></div>`);
  add(`<div id="map-hint">CLICK A PLANET TO ENTER ITS SYSTEM · RIGHT-CLICK FOR OPTIONS · DRAG TO TURN · SCROLL TO ZOOM</div>`);
  add(`<div id="map-empty">No knowledge map yet.<br>Import one from a Graphify run:<br>
    <code>python graphify_galaxy.py import path/to/graphify-out/graph.json --name my-code</code></div>`);
  function note(text, ok) {
    const el = $('map-note'); el.textContent = text || ''; el.className = ok ? 'ok' : '';
    if (text) setTimeout(() => { if (el.textContent === text) el.textContent = ''; }, 3500);
  }

  // ---------- what the galaxy holds (rebuilt when your notes change) ----------
  let PLANETS, STARS, REL_LINKS, MEMBERS, NEIGH;
  function index() {
    PLANETS = GRAPH.nodes.filter(isPlanet);
    STARS = GRAPH.nodes.filter(n => !isPlanet(n));
    REL_LINKS = GRAPH.links.filter(l => !l.orbit);
    MEMBERS = new Map();
    for (const n of STARS) { const k = keyOf(n); if (!MEMBERS.has(k)) MEMBERS.set(k, []); MEMBERS.get(k).push(n); }
    for (const [, ms] of MEMBERS) ms.sort((a, b) => CLUSTERS.degree.get(b.id) - CLUSTERS.degree.get(a.id));
    NEIGH = new Map(GRAPH.nodes.map(n => [n.id, []]));
    for (const l of REL_LINKS) {
      const a = NEIGH.get(endId(l.source)), b = NEIGH.get(endId(l.target));
      if (a && b) { a.push([l, endId(l.target)]); b.push([l, endId(l.source)]); }
    }
  }
  index();

  const ANY = EXTRA.some(x => x.nodes.length);
  if (!NOTES_SHOWN && !GRAPH.nodes.length) $('map-empty').style.display = 'block';
  if (!ANY) $('map-hint').style.display = 'none';
  if (!NOTES_SHOWN) {                       // the count line speaks for the notes when they're shown
    const inferred = REL_LINKS.filter(l => l.confidence && l.confidence !== 'EXTRACTED').length;
    $('node-count').textContent = EXTRA.length
      ? `${EXTRA.map(x => x.dataset.title || x.dataset.name).join(' + ')} · ${PLANETS.length} systems · ${STARS.length} nodes · ${REL_LINKS.length} links` +
        (inferred ? ` (${inferred} inferred)` : '')
      : 'No sources shown';
  }

  // ---------- sources: what the galaxy shows (remembered; a reload draws it) ----------
  function go(params) {
    const q = new URLSearchParams(location.search);
    for (const [k, v] of Object.entries(params)) v == null ? q.delete(k) : q.set(k, v);
    location.search = q.toString();
  }
  let DATASETS = [];
  fetch('graphify/datasets').then(r => r.json()).then(d => { DATASETS = d.datasets || []; })
    .catch(() => {}).then(() => { $('map-refresh').disabled = !EXTRA.length; });
  function renderSources() {
    const on = new Set(EXTRA.map(x => x.dataset.name));
    const row = (key, title, n, ro, checked) =>
      `<label><input type="checkbox" data-src="${esc(key)}"${checked ? ' checked' : ''}><span>${esc(title)}</span>` +
      (ro ? '<span class="ro">READ-ONLY</span>' : '') + `<span class="n">${n}</span></label>`;
    $('map-sources').innerHTML = '<h4>SOURCES</h4>' +
      row('notes', 'Personal notes', NOTES_GRAPH.nodes.length, false, NOTES_SHOWN) +
      DATASETS.map(m => row('ds:' + m.name, m.title || m.name, (m.stars || 0) + (m.planets || 0), true, on.has(m.name))).join('') +
      (DATASETS.length ? '' : '<div class="ro" style="padding:3px 0">No other sources imported.</div>') +
      '<div class="row"><button class="map-chip" id="map-sources-cancel">CANCEL</button><button class="map-chip" id="map-sources-apply">SHOW</button></div>';
    $('map-sources-cancel').onclick = () => { $('map-sources').style.display = 'none'; };
    $('map-sources-apply').onclick = () => {
      const boxes = [...$('map-sources').querySelectorAll('input[data-src]')];
      saveSourcePrefs({ notes: boxes.some(b => b.dataset.src === 'notes' && b.checked),
                        datasets: boxes.filter(b => b.checked && b.dataset.src.startsWith('ds:')).map(b => b.dataset.src.slice(3)) });
      go({ map: null });
    };
  }
  function toggleSources(anchor) {
    const el = $('map-sources');
    if (el.style.display === 'block') { el.style.display = 'none'; return; }
    renderSources();
    const r = anchor.getBoundingClientRect();
    el.style.left = r.left + 'px'; el.style.top = (r.bottom + 6) + 'px'; el.style.display = 'block';
  }
  const chip = $('graphify-chip');
  if (chip) chip.onclick = e => toggleSources(e.currentTarget);
  $('map-refresh').onclick = async () => {
    if (!EXTRA.length) return;
    $('map-refresh').disabled = true;
    try {
      for (const x of EXTRA) {
        const r = await fetch('graphify/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: x.dataset.name }) });
        const d = await r.json();
        if (!d.ok) throw new Error(d.error || 'Refresh failed.');
      }
      location.reload();
    } catch (e) { note(e.message); $('map-refresh').disabled = false; }
  };
  $('map-look').value = GALAXY_LOOK;
  $('map-look').onchange = e => go({ look: e.target.value });
  if (CIN) {
    $('map-quality').value = CIN.quality();
    $('map-quality').onchange = e => CIN.setQuality(e.target.value);
    CIN.onQuality(q => { $('map-quality').value = q; });
  } else $('map-quality').style.display = 'none';

  // ---------- what is shown: the galaxy (the best-connected of each system) or one system ----------
  const BUDGET = 500;                       // stars drawn in the whole-galaxy view (each is a draw call or two)
  let overview;                             // read-only stars in the galaxy view; your notes are always drawn
  function computeOverview() {
    overview = new Set();
    const total = STARS.filter(n => n.readOnly).length;
    for (const [, ms] of MEMBERS) {
      const ro = ms.filter(n => n.readOnly);
      const take = total <= 600 ? ro.length : Math.max(3, Math.round(BUDGET * ro.length / total));
      ro.slice(0, take).forEach(n => overview.add(n.id));
    }
  }
  computeOverview();
  // Unlabelled systems (named only on hover, see galaxy-cinematic.js) can be hidden
  // from the galaxy view: a display filter, remembered; inside a system it never applies.
  const UNNAMED_KEY = 'jarvis.map.unnamed';
  const NAMED = CIN && CIN.namedPlanets ? CIN.namedPlanets() : null;   // null: every system is labelled
  let hideUnnamed = false;
  try { hideUnnamed = !!NAMED && localStorage.getItem(UNNAMED_KEY) === 'hide'; } catch (e) {}
  const unnamedKey = k => !!NAMED && !!k && k[0] === 'p' && !NAMED.has(keyId(k));
  let systemKey = null, selected = null, context = new Set();
  function nodeShown(n) {
    if (!systemKey && hideUnnamed && unnamedKey(isPlanet(n) ? 'p' + n.id : keyOf(n))) return false;
    if (isPlanet(n)) return true;
    if (!n.readOnly && !systemKey) return true;
    if (systemKey) return keyOf(n) === systemKey || context.has(n.id);
    return overview.has(n.id);
  }
  function setUnnamed(hide) {
    hideUnnamed = hide;
    if (CIN && CIN.setHidden) CIN.setHidden(hide ? PLANETS.map(p => 'p' + p.id).filter(unnamedKey) : []);
    applyVisibility();
  }
  function applyVisibility() {
    const shownIds = new Set(GRAPH.nodes.filter(nodeShown).map(n => n.id));
    Graph.nodeVisibility(n => shownIds.has(n.id));
    Graph.linkVisibility(l => {
      const s = endId(l.source), t = endId(l.target);
      if (!shownIds.has(s) || !shownIds.has(t)) return false;
      const ns = CLUSTERS.byId.get(s), nt = CLUSTERS.byId.get(t);
      if (GALAXY_LOOK === 'classic' && ns && nt && !ns.readOnly && !nt.readOnly) return true;   // the classic look draws every note link, as before
      if (l.orbit) return !!systemKey && keyOf(CLUSTERS.byId.get(t)) === systemKey;   // spokes only inside a system
      if (systemKey) return keyOf(CLUSTERS.byId.get(s)) === systemKey || keyOf(CLUSTERS.byId.get(t)) === systemKey;
      return sameCluster(l);                // between systems, the bridges speak for them
    });
  }
  setUnnamed(hideUnnamed);
  if (NAMED) {
    $('map-unnamed').value = hideUnnamed ? 'hide' : 'show';
    $('map-unnamed').onchange = e => {
      try { localStorage.setItem(UNNAMED_KEY, e.target.value); } catch (err) {}
      setUnnamed(e.target.value === 'hide'); e.target.blur();
    };
  } else $('map-unnamed').style.display = 'none';

  const DIM = 'rgba(255,255,255,0.12)';
  function paint() {
    const near = selected ? new Set([selected.id, ...NEIGH.get(selected.id).map(([, o]) => o)]) : null;
    setNodeColors(n => {
      if (near) return near.has(n.id) || (isPlanet(n) && 'p' + n.id === systemKey) ? starColor(n) : DIM;
      if (!systemKey) return starColor(n);
      return keyOf(n) === systemKey || context.has(n.id) ? starColor(n) : DIM;
    });
  }
  const afterRedraw = fn => requestAnimationFrame(() => requestAnimationFrame(fn));

  let starLabels = [];
  function clearStarLabels() { for (const [obj, s] of starLabels) obj.remove(s); starLabels = []; }
  function addStarLabels() {
    clearStarLabels();
    if (!systemKey) return;
    for (const n of (MEMBERS.get(systemKey) || []).slice(0, 12)) {
      const obj = n.__threeObj;
      if (!obj) continue;
      const s = makeLabelSprite(n.label.length > 34 ? n.label.slice(0, 33) + '…' : n.label, '#dfe7f5');
      s.scale.multiplyScalar(0.56); s.position.set(0, -6, 0); s.material.opacity = 0.72; s.material.fog = false;
      obj.add(s); starLabels.push([obj, s]);
    }
  }

  // ---------- entering and leaving a system ----------
  function enterSystem(p, then) {
    const k = 'p' + p.id;
    if (systemKey !== k) {
      systemKey = k; context = new Set();
      for (const n of MEMBERS.get(k) || []) for (const [, o] of NEIGH.get(n.id)) if (keyOf(CLUSTERS.byId.get(o)) !== k) context.add(o);
      applyVisibility();
    }
    if (CIN) CIN.focus(k);
    const ms = MEMBERS.get(k) || [];
    let r = 30;
    for (const n of ms) r = Math.max(r, Math.hypot((n.x || 0) - p.x, (n.y || 0) - p.y, (n.z || 0) - p.z));
    const d = Math.min(r * 3.3 + 110, 1100);
    const cam = Graph.cameraPosition();
    let vx = cam.x - p.x, vz = cam.z - p.z; const vl = Math.hypot(vx, vz) || 1; vx /= vl; vz /= vl;
    window.__userInteracted = true;
    Graph.cameraPosition({ x: p.x + vx * d, y: p.y + d * 0.5, z: p.z + vz * d }, { x: p.x, y: p.y, z: p.z }, 1800);
    $('map-system').style.display = 'flex'; $('map-hint').style.display = 'none';
    $('map-sys-dot').style.color = clusterColor(k);
    $('map-sys-name').textContent = p.label;
    $('map-sys-meta').textContent = `${ms.length} nodes · ${context.size} linked from other systems`;
    renderLegend();
    afterRedraw(() => { paint(); addStarLabels(); if (then) then(); });
  }
  function leaveSystem(reset) {
    selected = null; systemKey = null; context = new Set();
    clearStarLabels(); applyVisibility();
    if (CIN) CIN.focus(null);
    $('map-system').style.display = 'none'; $('map-panel').style.display = 'none';
    if (ANY) $('map-hint').style.display = '';
    renderLegend();
    afterRedraw(paint);
    if (reset !== false) resetGalaxyView();
  }

  // ---------- details ----------
  function select(n) { selected = isPlanet(n) ? null : n; paint(); showDetails(n); }
  function showDetails(n) {
    const k = keyOf(n), p = isPlanet(n) ? n : planetOf(k), color = clusterColor(k);
    ['panel', 'inbox-panel', 'loops-panel'].forEach(id => { const el = $(id); if (el) el.style.display = 'none'; });
    let html = `<button class="close" title="Close">×</button>`;
    if (isPlanet(n)) {
      const ms = MEMBERS.get(k) || [];
      html += `<h4>SYSTEM</h4><div class="title">${esc(n.label)}</div>
        <div class="sub"><span class="map-dot" style="color:${color}"></span>${ms.length} nodes</div>
        <div class="where">${esc(n.excerpt)}</div><h4>BEST CONNECTED</h4>` +
        ms.slice(0, 16).map(m => `<div class="rel"><span class="r">${CLUSTERS.degree.get(m.id) - 1} links</span><a data-id="${m.id}">${esc(m.label)}</a></div>`).join('');
    } else {
      const g = n.graphify || {};
      const where = g.source_file ? `${g.source_file}${g.source_location ? ' · ' + g.source_location : ''}` : '';
      const rels = NEIGH.get(n.id);
      html += `<h4>${esc((n.group || 'node').toUpperCase())}</h4><div class="title">${esc(n.label)}</div>
        <div class="sub"><span class="map-dot" style="color:${color}"></span>${esc(p ? p.label : 'Unassigned')}</div>` +
        (where ? `<div class="where">${esc(where)}</div>` : '') +
        (n.text ? `<h4>DOCUMENT (READ-ONLY)</h4><div class="doc">${esc(n.text)}</div>` : '') + `<h4>${rels.length} CONNECTIONS</h4>` +
        rels.slice(0, 40).map(([l, o]) => {
          const other = CLUSTERS.byId.get(o), out = endId(l.source) === n.id;
          return `<div class="rel"><span class="r">${esc(out ? l.relation || 'related' : '← ' + (l.relation || 'related'))}</span>` +
                 `<a data-id="${o}">${esc(other.label)}</a>${l.confidence && l.confidence !== 'EXTRACTED' ? ' <span class="inf">' + esc(l.confidence) + '</span>' : ''}</div>`;
        }).join('') + (rels.length > 40 ? `<div class="rel"><span class="r"></span>… and ${rels.length - 40} more</div>` : '');
    }
    const panel = $('map-panel');
    panel.innerHTML = html; panel.style.display = 'block'; panel.scrollTop = 0;
    panel.querySelector('.close').onclick = closeDetails;
    panel.querySelectorAll('a[data-id]').forEach(a => a.onclick = () => goTo(CLUSTERS.byId.get(parseNodeId(a.dataset.id))));
  }
  function closeDetails() { $('map-panel').style.display = 'none'; selected = null; paint(); }
  function goTo(n) {
    if (!n) return;
    if (!n.readOnly) {                        // a note: the page's own panel and fly-to, as a click does
      if (systemKey) leaveSystem(false);
      onGalaxyNodeClick(n); return;
    }
    const p = isPlanet(n) ? n : planetOf(keyOf(n));
    if (!p) { select(n); return; }
    if (systemKey !== 'p' + p.id || isPlanet(n)) enterSystem(p, () => select(n));
    else select(n);
  }

  // ---------- the right-click menu (the page's own menu, with map actions only) ----------
  function copy(text, what) {
    const done = () => note(`${what} copied.`, true), fail = () => note(`Couldn't copy the ${what.toLowerCase()}.`);
    try { navigator.clipboard.writeText(text).then(done, fail); } catch (e) { fail(); }
  }
  function menu(n, ev) {
    const m = $('star-menu');
    if (!m) return;
    m.innerHTML = '';
    const k = keyOf(n), p = isPlanet(n) ? n : planetOf(k), g = n.graphify || {};
    const head = document.createElement('div'); head.className = 'head';
    head.textContent = isPlanet(n) ? `System: ${n.label}  ·  ${(MEMBERS.get(k) || []).length} nodes`
                                   : `${n.label}${p ? '  ·  in ' + p.label : ''}`;
    m.appendChild(head);
    const item = (label, fn) => { const b = document.createElement('button'); b.textContent = label;
      b.onclick = () => { m.style.display = 'none'; fn(); }; m.appendChild(b); };
    const hr = () => m.appendChild(document.createElement('hr'));
    if (isPlanet(n)) {
      if (systemKey === k) item('Back to the galaxy', leaveSystem); else item('Enter this system', () => enterSystem(n));
      item('Show its best-connected nodes', () => goTo(n));
    } else {
      item('Details and connections', () => goTo(n));
      if (p && systemKey !== k) item(`Enter its system (${p.label})`, () => enterSystem(p));
      if (systemKey) item('Back to the galaxy', leaveSystem);
    }
    hr();
    item('Copy name', () => copy(n.label, 'Name'));
    if (g.source_file) item('Copy file and line', () => copy(g.source_file + (g.source_location ? ':' + String(g.source_location).replace(/^L/, '') : ''), 'Location'));
    item('Find in the galaxy…', () => { $('map-find').focus(); $('map-find').select(); });
    hr();
    const info = document.createElement('div'); info.className = 'map-info';
    info.textContent = n.system ? 'A system of your notes (their folder). Open a note to rename, link, file or delete it.'
      : 'Map nodes come from your code and documents and are read-only here. Rename, link, categories and delete are for your notes.';
    m.appendChild(info);
    const x = (ev && ev.clientX) || window.innerWidth / 2, y = (ev && ev.clientY) || window.innerHeight / 2;
    m.style.display = 'block';
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - m.offsetWidth - 8)) + 'px';
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - m.offsetHeight - 8)) + 'px';
  }

  // ---------- the legend of systems ----------
  function renderLegend() {
    const el = $('map-legend');
    if (!PLANETS.length) { el.style.display = 'none'; return; }
    const size = p => (MEMBERS.get('p' + p.id) || []).length;
    const ranked = [...PLANETS].sort((a, b) => size(b) - size(a));
    const SHOW = 14;
    el.innerHTML = `<h4>${PLANETS.length} SYSTEMS</h4>` + ranked.slice(0, SHOW).map(p =>
      `<div class="sys${systemKey === 'p' + p.id ? ' on' : ''}" data-id="${p.id}"><span class="map-dot" style="color:${clusterColor('p' + p.id)}"></span>` +
      `<span>${esc(p.label)}</span><span class="n">${size(p)}</span></div>`).join('') +
      (ranked.length > SHOW ? `<div class="more">and ${ranked.length - SHOW} smaller — use Find</div>` : '');
    el.querySelectorAll('.sys').forEach(d => d.onclick = () => goTo(CLUSTERS.byId.get(parseNodeId(d.dataset.id))));
  }
  renderLegend();

  // ---------- find ----------
  $('map-names').innerHTML = GRAPH.nodes.slice(0, 4000).map(n => `<option value="${esc(n.label)}">`).join('');
  $('map-find').addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    const q = e.target.value.trim().toLowerCase();
    if (!q) return;
    const hit = GRAPH.nodes.find(n => n.label.toLowerCase() === q) || GRAPH.nodes.find(n => n.label.toLowerCase().includes(q));
    if (hit) { goTo(hit); e.target.blur(); } else note(`Nothing called “${e.target.value}” in the galaxy.`);
  });

  // ---------- keys and buttons ----------
  $('map-leave').onclick = () => leaveSystem();
  // Your notes changed (a capture, a link, a delete): the galaxy was redrawn; follow it.
  GALAXY_FX.onData.push(() => { index(); computeOverview(); applyVisibility(); renderLegend(); });
  $('map-reset').onclick = e => { e.currentTarget.blur(); leaveSystem(); };
  document.addEventListener('keydown', e => {
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    if (e.key === 'Escape') { if (selected || $('map-panel').style.display === 'block') closeDetails(); else if (systemKey) leaveSystem(); }
    if (e.key === 'Home' && systemKey) leaveSystem();
  });

  // The page asks (index.html's click handlers, in the map view).
  window.mapNodeClick = goTo;
  window.mapNodeMenu = menu;
})();
