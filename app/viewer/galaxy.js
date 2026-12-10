// galaxy.js -- the 3D galaxy, shared by the notes page (index.html) and the
// Graphify page (graphify.html). The page supplies GRAPH (its data) and, if it
// wants clicks, onGalaxyNodeClick / onGalaxyNodeRightClick.
// The look: "classic" (as it has always been) or "cinematic" (galaxy-cinematic.js
// adds the depth, nebulae, bridges and bloom). ?look=... wins over the page's default.
const GALAXY_LOOK = (() => {
  const want = new URLSearchParams(location.search).get('look') || window.GALAXY_DEFAULT_LOOK || 'classic';
  return want === 'cinematic' ? 'cinematic' : 'classic';
})();
// Hooks the cinematic look fills in; empty, everything behaves as before.
const GALAXY_FX = { decorate: null, cameraDistance: null, elevation: null, onData: [] };

// ---------- Starfield background ----------
(function starfield() {
  if (GALAXY_LOOK === 'cinematic') return;   // the cinematic look paints its own sky
  const canvas = document.getElementById('starfield');
  const ctx = canvas.getContext('2d');
  // 3.9.0: drawn at the screen's real pixel density (sharp on high-DPI
  // screens), more stars, with a slight colour tint and a few bright ones.
  let dpr = 1;
  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(window.innerWidth * dpr); canvas.height = Math.round(window.innerHeight * dpr);
    canvas.style.width = window.innerWidth + 'px'; canvas.style.height = window.innerHeight + 'px';
  }
  resize();
  window.addEventListener('resize', resize);
  const TINTS = ['#ffffff', '#ffffff', '#ffffff', '#cfdcff', '#fff1d6', '#dfe8ff'];
  const stars = Array.from({ length: 700 }, () => ({
    x: Math.random(),                 // 3.5.1: fractions of the screen, so the sky
    y: Math.random(),                 // fills any window size after a resize
    r: Math.random() < 0.04 ? Math.random() * 0.8 + 1.2 : Math.random() * 0.9 + 0.25,
    a: Math.random(),
    da: (Math.random() - 0.5) * 0.012,
    c: TINTS[Math.floor(Math.random() * TINTS.length)],
  }));
  function draw() {
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    for (const s of stars) {
      s.a += s.da;
      if (s.a < 0 || s.a > 1) s.da *= -1;
      ctx.globalAlpha = Math.max(0, Math.min(1, s.a));
      ctx.fillStyle = s.c;
      ctx.beginPath();
      ctx.arc(s.x * canvas.width, s.y * canvas.height, s.r * dpr, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    requestAnimationFrame(draw);
  }
  draw();
})();

// ---------- Color per group ----------
const GROUP_COLORS = {
  clients: '#ff9f6f',
  projects: '#6fd3ff',
  team: '#c98fff',
  processes: '#ffe36f',
  finance: '#6fff9f',
  marketing: '#ff6fb3',
  meetings: '#9fa8ff',
  general: '#cccccc',
  captures: '#8fb4ff',
  categories: '#ffb347',      // 3.9.0: category planets
};
const isPlanet = n => n.group === 'categories';
function colorFor(group) { return GROUP_COLORS[group] || '#8fa0ff'; }

// ---------- 3D Graph ----------
// 3.9.0: sharper and glowing. Smoothed edges (antialias), drawn at the
// screen's real pixel density, rounder spheres, and a soft glow around every
// star (the pack's "nodes glowing"). Categories are planets: bigger, amber,
// with a ring, and the notes filed in them orbit close by.
// 2026-10-18 (galaxy polish): stars are small, unlit, bright cores inside an
// additive glow, sized by how connected the note is; each category (planet)
// and the notes orbiting it share one hue, so a cluster reads as one family.
const GLOW = { SIZE: 22, PLANET_SIZE: 64, OPACITY: 0.62, DIM_OPACITY: 0.05, CORE_WHITE: 0.45 };   // CORE_WHITE: how far a star's core is lifted towards white
let glowTexture = null;
const glowSprites = new Map();       // node id -> its glow, so highlights can dim it too
const starCores = new Map();         // node id -> its core mesh (same reason)
// Cluster colours: 16 clearly different hues. Each category is given its own
// (picked by its name, so it keeps it from day to day), and no two share one
// until all 16 are in use.
const CLUSTER_PALETTE = ['#4fc3ff', '#9d7bff', '#ff7eb6', '#ffcc5c', '#4ee6a6', '#ff8a5c', '#6f8dff', '#e27bff',
                         '#3fd4d4', '#c3e25a', '#ffa63d', '#ff5f7a', '#8be3ff', '#b9a2ff', '#7cf0d2', '#f2e6a0'];
function hashString(s) { let h = 2166136261; for (const ch of String(s)) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); } return h >>> 0; }
const endId = l => (typeof l === 'object' && l !== null ? l.id : l);
// Node ids: a note's is its number; another source's is a "ds:<dataset>:<id>" string.
const parseNodeId = s => (/^-?\d+$/.test(String(s)) ? Number(s) : String(s));
const keyId = k => parseNodeId(k.slice(1));   // a cluster key 'p<id>' -> the planet's id
// Which cluster a note belongs to: the planet it orbits, else its folder.
function clusterInfo() {
  const byId = new Map(GRAPH.nodes.map(n => [n.id, n]));
  const key = new Map(), degree = new Map();
  for (const n of GRAPH.nodes) { key.set(n.id, isPlanet(n) ? 'p' + n.id : 'g' + n.group); degree.set(n.id, 0); }
  for (const l of GRAPH.links) {
    const s = byId.get(endId(l.source)), t = byId.get(endId(l.target));
    if (!s || !t) continue;
    degree.set(s.id, degree.get(s.id) + 1); degree.set(t.id, degree.get(t.id) + 1);
    if (l.orbit) {
      if (isPlanet(s) && !isPlanet(t)) key.set(t.id, 'p' + s.id);
      if (isPlanet(t) && !isPlanet(s)) key.set(s.id, 'p' + t.id);
    }
  }
  return { key, degree, byId, color: paletteFor(key, byId) };
}
// Which palette colour each cluster gets: its name picks a slot; if that slot
// is taken, the next free one. Names are placed in a fixed (hash) order, so the
// same set of categories always comes out the same.
function paletteFor(key, byId) {
  const names = new Map();                  // cluster key -> the name that picks its colour
  for (const k of new Set(key.values())) {
    if (k[0] === 'p') { const p = byId.get(keyId(k)); names.set(k, p ? p.label : k); }
    else { const g = k.slice(1); if (g !== 'captures' && g !== 'general' && !GROUP_COLORS[g]) names.set(k, g); }
  }
  const order = [...names.keys()].sort((a, b) => (hashString(names.get(a)) - hashString(names.get(b))) || (names.get(a) < names.get(b) ? -1 : 1));
  const used = new Set(), out = new Map(), N = CLUSTER_PALETTE.length;
  for (const k of order) {
    let slot = hashString(names.get(k)) % N;
    if (used.size < N) while (used.has(slot)) slot = (slot + 1) % N;
    used.add(slot);
    out.set(k, CLUSTER_PALETTE[slot]);
  }
  return out;
}
let CLUSTERS = clusterInfo();
function clusterColor(k) {
  if (!k) return '#8fa0ff';
  if (CLUSTERS.color && CLUSTERS.color.has(k)) return CLUSTERS.color.get(k);
  const g = k.slice(1);
  return g === 'captures' || g === 'general' ? '#9fb4e8' : (GROUP_COLORS[g] || CLUSTER_PALETTE[hashString(g) % CLUSTER_PALETTE.length]);
}
// The colour a star is drawn in (its cluster's), used wherever colours are restored.
function starColor(n) { return clusterColor(CLUSTERS.key.get(n.id)); }
function makeLabelSprite(text, color) {
  const c = document.createElement('canvas');
  const g = c.getContext('2d');
  const font = '600 44px "Segoe UI", system-ui, sans-serif';
  g.font = font;
  const w = Math.ceil(g.measureText(text).width) + 40;
  c.width = w; c.height = 72;
  g.font = font;
  g.textAlign = 'center'; g.textBaseline = 'middle';
  g.shadowColor = 'rgba(0,0,0,0.9)'; g.shadowBlur = 10;
  g.fillStyle = color;
  g.fillText(text, w / 2, 36);
  const tex = new THREE.CanvasTexture(c);
  tex.minFilter = THREE.LinearFilter;
  // the same size on screen near or far (sizeAttenuation off): readable, never a billboard
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false, opacity: 0.9,
                                                        sizeAttenuation: false }));
  const h = 0.026;                      // about 23px tall in a 900px-high window
  s.scale.set(h * w / 72, h, 1);
  s.raycast = () => {};                 // labels never steal a click from a star
  return s;
}
function makeGlowTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 128;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grad.addColorStop(0, 'rgba(255,255,255,1)');
  grad.addColorStop(0.18, 'rgba(255,255,255,0.55)');
  grad.addColorStop(0.45, 'rgba(255,255,255,0.12)');
  grad.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grad; g.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(c);
}
function starDecoration(n) {
  if (!window.THREE) return null;            // 3D library missing: plain spheres, nothing breaks
  glowTexture = glowTexture || makeGlowTexture();
  const color = starColor(n);
  const group = new THREE.Group();
  const planet = isPlanet(n);
  const deg = CLUSTERS.degree.get(n.id) || 0;
  const r = planet ? 7.5 : Math.min(4.2, 1.7 + 0.55 * Math.sqrt(deg));   // more connected, a little bigger
  const core = new THREE.Mesh(new THREE.SphereGeometry(r, planet ? 32 : 16, planet ? 32 : 12),
    planet ? new THREE.MeshPhongMaterial({ color, emissive: new THREE.Color(color).multiplyScalar(0.35), shininess: 18,
                                           transparent: true })
           : new THREE.MeshBasicMaterial({ color: new THREE.Color(color).lerp(new THREE.Color('#ffffff'), GLOW.CORE_WHITE), transparent: true }));
  group.add(core);
  starCores.set(n.id, core);
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({
    map: glowTexture, color, transparent: true, opacity: GLOW.OPACITY,
    blending: THREE.AdditiveBlending, depthWrite: false }));
  const size = planet ? GLOW.PLANET_SIZE : GLOW.SIZE * (r / 2.4);
  glow.scale.set(size, size, 1);
  glow.raycast = () => {};              // the glow is light, not a target: clicks go to the star itself
  group.add(glow);
  glowSprites.set(n.id, glow);
  if (planet) {                         // a planet's ring and its name, always readable
    const ring = new THREE.Mesh(new THREE.RingGeometry(11, 15.5, 72),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.4, side: THREE.DoubleSide, depthWrite: false }));
    ring.rotation.x = Math.PI / 2.4;
    ring.raycast = () => {};
    group.add(ring);
    const label = makeLabelSprite(n.label, '#f3ecdf');
    label.userData.isLabel = true;
    label.position.set(0, -14, 0);
    group.add(label);
  }
  if (GALAXY_FX.decorate) GALAXY_FX.decorate(n, group, { core, glow, planet, color });
  return group;
}
// Every colour change goes through here, so the glows dim with their stars.
function setNodeColors(fn) {
  Graph.nodeColor(fn);
  for (const n of GRAPH.nodes) {
    const glow = glowSprites.get(n.id), core = starCores.get(n.id);
    const c = fn(n);
    const dim = typeof c === 'string' && c.startsWith('rgba(255,255,255,0.1');
    if (glow) {
      glow.material.opacity = dim ? GLOW.DIM_OPACITY : GLOW.OPACITY;
      if (!dim) glow.material.color.set(c);
    }
    if (core) {
      core.material.opacity = dim ? 0.18 : 1;
      if (!dim) core.material.color.set(isPlanet(n) ? c : new THREE.Color(c).lerp(new THREE.Color('#ffffff'), GLOW.CORE_WHITE));
    }
  }
}

// The galaxy needs two external CDN scripts (three.js, 3d-force-graph).
// If either failed to load (offline, CDN outage, a blocked host), calling
// ForceGraph3D(...) here would throw and, since everything from here down
// is one script block, silently kill chat, voice, capture and focus along
// with it. A no-op stand-in keeps every `Graph.foo().bar()` call below
// harmless (every property access returns a chainable function) so the rest
// of Jarvis keeps working; only the 3D view itself is unavailable.
const GALAXY_AVAILABLE = typeof THREE !== 'undefined' && typeof ForceGraph3D !== 'undefined';
function makeNoopGraph() {
  const proxy = new Proxy(function () {}, {
    get: (_t, prop) => (prop === 'then' ? undefined : (() => proxy)),
    apply: () => proxy,
  });
  return proxy;
}
if (!GALAXY_AVAILABLE) {
  const el = document.getElementById('graph');
  el.style.display = 'flex';
  el.style.alignItems = 'center';
  el.style.justifyContent = 'center';
  el.style.color = 'rgba(255,255,255,0.4)';
  el.style.font = '14px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  el.style.textAlign = 'center';
  el.style.padding = '0 24px';
  el.textContent = "The galaxy view couldn't load (a required script didn't arrive) — chat, capture, voice and focus still work.";
}
const Graph = GALAXY_AVAILABLE
  ? ForceGraph3D({ controlType: 'orbit', rendererConfig: { antialias: true, alpha: true, powerPreference: 'high-performance' } })(document.getElementById('graph'))
    .graphData(GRAPH)
    .backgroundColor('rgba(0,0,0,0)')
    .nodeLabel(n => isPlanet(n) ? `Category: ${n.label}` : n.label)
    .nodeColor(n => starColor(n))
    .nodeVal(n => isPlanet(n) ? 16 : 2)
    .nodeResolution(24)
    .nodeOpacity(0.95)
    .nodeThreeObjectExtend(false)            // 2026-10-18: our own bright core + glow replaces the shaded sphere
    .nodeThreeObject(n => starDecoration(n))
    .linkColor(l => linkColor(l))
    .linkOpacity(0.55)
    .warmupTicks(120)                        // open on a settled galaxy, not a burst of motion
    .cooldownTime(9000)
    // The page decides what a click means (the notes page: read the note and
    // its right-click actions; the Graphify page: read-only details).
    .onNodeRightClick((node, ev) => { if (typeof onGalaxyNodeRightClick === 'function') onGalaxyNodeRightClick(node, ev); })
    .onNodeClick(node => { if (typeof onGalaxyNodeClick === 'function') onGalaxyNodeClick(node); })
  : makeNoopGraph();

// A standalone note with no links is a legitimate outcome, not a bug, but
// the physics engine has nothing pulling an unlinked node back toward the
// cluster, so repulsion alone can push it arbitrarily far away over time.
// This just caps how far ANY node can drift, linked or not, without
// touching which notes are actually related to which.
// 3.9.0: sharp on high-density screens (capped at 2x so big monitors stay smooth).
try { Graph.renderer().setPixelRatio(Math.min(window.devicePixelRatio || 1, 2)); } catch (e) {}
// Notes filed in a category sit close to its planet, like moons.
// 2026-10-18: links inside a cluster hold it together; links between clusters
// are drawn but pull only gently, so the families stay apart and readable.
function sameCluster(l) { return CLUSTERS.key.get(endId(l.source)) === CLUSTERS.key.get(endId(l.target)); }
function linkColor(l) {
  if (l.orbit) return hexToRgba(clusterColor(CLUSTERS.key.get(endId(l.source))), 0.28);
  return sameCluster(l) ? hexToRgba(starColor(CLUSTERS.byId.get(endId(l.source)) || {}), 0.2) : 'rgba(170,190,255,0.09)';
}
function hexToRgba(hex, a) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!m) return `rgba(200,210,255,${a})`;
  const v = parseInt(m[1], 16);
  return `rgba(${v >> 16},${(v >> 8) & 255},${v & 255},${a})`;
}
try {
  Graph.d3Force('link').distance(l => l.orbit ? 20 : sameCluster(l) ? 34 : 120)
                       .strength(l => l.orbit ? 0.9 : sameCluster(l) ? 0.35 : 0.015);
  Graph.d3Force('charge').strength(n => isPlanet(n) ? -140 : -38).distanceMax(260);
} catch (e) {}

// 2026-10-18: the galaxy's shape. Each cluster has a home on a gently tilted
// disc around the sun (biggest clusters nearest the centre, spread by the
// golden angle so they never bunch up); its notes are drawn towards it, the
// disc is kept fairly flat, and nothing crowds the sun. Layout only -- which
// notes exist and which are linked is never touched.
const DISC = { INNER: 120, STEP: 34, PULL_PLANET: 0.12, PULL_STAR: 0.045, FLATTEN: 0.035, SUN_CLEAR: 55 };
function clusterForce() {
  let nodes = [], anchors = new Map();
  function layout() {
    CLUSTERS = clusterInfo();
    const sizes = new Map();
    for (const n of nodes) { const k = CLUSTERS.key.get(n.id); sizes.set(k, (sizes.get(k) || 0) + 1); }
    const keys = [...sizes.keys()].sort((a, b) => (sizes.get(b) - sizes.get(a)) || (hashString(a) - hashString(b)));
    anchors = new Map();
    keys.forEach((k, i) => {
      const a = i * 2.39996323;                         // the golden angle
      const r = DISC.INNER + DISC.STEP * Math.sqrt(i) * 2.2 + Math.sqrt(sizes.get(k)) * 6;
      anchors.set(k, { x: r * Math.cos(a), y: (i % 2 ? 1 : -1) * 10, z: r * Math.sin(a) });
      if (GALAXY_LOOK === 'cinematic') MAX_DRIFT_RADIUS = Math.max(MAX_DRIFT_RADIUS || 520, r + 140);   // many clusters: room to spread
    });
  }
  function force(alpha) {
    for (const n of nodes) {
      const k = CLUSTERS.key.get(n.id), at = anchors.get(k);
      if (at) {
        const pull = (isPlanet(n) ? DISC.PULL_PLANET : DISC.PULL_STAR) * alpha;
        n.vx += (at.x - n.x) * pull;
        n.vz += (at.z - n.z) * pull;
        n.vy += (at.y - n.y) * pull * 0.5;
      }
      n.vy -= n.y * DISC.FLATTEN * alpha;
      const d = Math.hypot(n.x, n.y, n.z) || 1;
      if (d < DISC.SUN_CLEAR) { const push = (DISC.SUN_CLEAR - d) / d * 0.3 * alpha; n.vx += n.x * push; n.vz += n.z * push; }
    }
  }
  force.initialize = ns => { nodes = ns; layout(); };
  return force;
}
try { Graph.d3Force('cluster', clusterForce()); } catch (e) {}
// 5.8.0: the clusters' homes already place everything around the sun. The default
// centring force moved the whole galaxy's middle onto the sun, so a single system
// (e.g. only the sample notes) was pulled into it.
try { Graph.d3Force('center', null); } catch (e) {}
// After the data changes (a new note, a filing, undo), colours follow the clusters.
const _graphData = Graph.graphData.bind(Graph);
if (GALAXY_AVAILABLE) {
  Graph.graphData = function (d) {
    if (d === undefined) return _graphData();
    starCores.clear(); glowSprites.clear();
    CLUSTERS = clusterInfo();
    const out = _graphData(d);
    for (const fn of GALAXY_FX.onData) { try { fn(); } catch (e) {} }
    return out;
  };
}

// 2026-10-18: a faint spiral of dust in the disc, for depth. Purely scenery:
// not a node, never clickable, drawn once.
function addDust() {
  if (!GALAXY_AVAILABLE || GALAXY_LOOK === 'cinematic') return;   // the cinematic look brings its own
  const N = 2600, pos = new Float32Array(N * 3), col = new Float32Array(N * 3);
  const tints = [new THREE.Color('#8fb4ff'), new THREE.Color('#b69cff'), new THREE.Color('#ffd9a0'), new THREE.Color('#ffffff')];
  let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < N; i++) {
    const arm = i % 3, t = rnd(), r = 40 + Math.pow(t, 0.75) * 520;
    const a = arm * (Math.PI * 2 / 3) + r * 0.009 + (rnd() - 0.5) * 0.9;
    pos[i * 3] = r * Math.cos(a) + (rnd() - 0.5) * 30;
    pos[i * 3 + 1] = (rnd() - 0.5) * (26 - r * 0.02);
    pos[i * 3 + 2] = r * Math.sin(a) + (rnd() - 0.5) * 30;
    const c = tints[Math.floor(rnd() * tints.length)].clone().multiplyScalar(0.35 + 0.65 * (1 - t));
    col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
  const dust = new THREE.Points(geo, new THREE.PointsMaterial({ size: 2.4, map: makeGlowTexture(), vertexColors: true, transparent: true, opacity: 0.6,
                                                                 blending: THREE.AdditiveBlending, depthWrite: false }));
  dust.raycast = () => {};
  try { Graph.scene().add(dust); } catch (e) {}
}
addDust();
// Smooth, steady navigation: orbit controls keep the horizon level; damping
// eases rotation and zoom; you can't zoom through the sun or off into nothing.
try {
  const ctl = Graph.controls();
  ctl.enableDamping = true; ctl.dampingFactor = 0.08;
  ctl.rotateSpeed = 0.6; ctl.zoomSpeed = 0.9; ctl.panSpeed = 0.7;
  ctl.minDistance = 30; ctl.maxDistance = 1600;
} catch (e) {}

// A small, purely cosmetic sun at the galaxy's own centre, the same
// glow-sprite technique stars/planets already use (makeGlowTexture), plus a
// solid core, so it fits the existing visual language rather than adding a
// new one. It sits directly in the scene (not a graph node), so the force
// simulation never moves or links it.
let SUN_GROUP = null;                 // the cinematic look swaps in its own star
function addSun() {
  if (!GALAXY_AVAILABLE) return;
  const sun = SUN_GROUP = new THREE.Group();
  sun.add(new THREE.Mesh(
    new THREE.SphereGeometry(9, 32, 32),
    new THREE.MeshBasicMaterial({ color: '#ffdf9a' })
  ));
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({
    map: makeGlowTexture(), color: '#ffcf6b', transparent: true, opacity: 0.7,
    blending: THREE.AdditiveBlending, depthWrite: false,
  }));
  glow.scale.set(85, 85, 1);
  sun.add(glow);
  try { Graph.scene().add(sun); } catch (e) {}
}
addSun();

var MAX_DRIFT_RADIUS = Math.max(520, MAX_DRIFT_RADIUS || 0);   // var: clusterForce (above) may have widened it already
Graph.onEngineTick(() => {
  GRAPH.nodes.forEach(n => {
    const dist = Math.hypot(n.x || 0, n.y || 0, n.z || 0);
    if (dist > MAX_DRIFT_RADIUS) {
      const k = MAX_DRIFT_RADIUS / dist;
      n.x *= k; n.y *= k; n.z *= k;
      if (n.vx) n.vx *= 0.3;
      if (n.vy) n.vy *= 0.3;
      if (n.vz) n.vz *= 0.3;
    }
  });
});

// 3.5.1: keep the galaxy filling and centred in ANY window size. The
// 3D view only reads the window size once, at start-up, so maximising,
// going fullscreen, resizing or moving to another monitor left it drawn at
// the old size (off-centre, or cut off). Now every resize re-sizes it, and
// the camera steps back in tall/narrow windows so the whole galaxy fits.
const BASE_DISTANCE = 560;           // 2026-10-18: the whole disc in view, seen from a little above
const CAMERA_ELEVATION = 0.42;       // height as a share of distance: the disc reads as a disc, not a line
const GALAXY_AIM = { x: 0, y: -45, z: 0 };   // aim a little low, so the disc sits above the chat bar
function cameraElevation() { return GALAXY_FX.elevation ? GALAXY_FX.elevation() : CAMERA_ELEVATION; }
function cameraDistance() {
  if (GALAXY_FX.cameraDistance) return GALAXY_FX.cameraDistance();
  const aspect = window.innerWidth / Math.max(1, window.innerHeight);
  return aspect >= 1 ? BASE_DISTANCE : Math.min(BASE_DISTANCE / aspect, BASE_DISTANCE * 2.5);
}
let resizeQueued = false;
function fitGalaxy() {
  resizeQueued = false;
  const el = document.getElementById('graph');
  Graph.width(el.clientWidth || window.innerWidth).height(el.clientHeight || window.innerHeight);
  if (window.__userInteracted) {
    // keep your angle, re-aim at the centre, at a distance that fits
    const c = Graph.cameraPosition();
    const len = Math.hypot(c.x, c.y, c.z) || 1;
    const d = Math.max(len, cameraDistance());
    Graph.cameraPosition({ x: c.x / len * d, y: c.y / len * d, z: c.z / len * d }, GALAXY_AIM);
  }
}
window.addEventListener('resize', () => { if (!resizeQueued) { resizeQueued = true; requestAnimationFrame(fitGalaxy); } });
document.addEventListener('fullscreenchange', () => setTimeout(fitGalaxy, 50));
fitGalaxy();

// slow idle rotation
let angle = 0;
(function idleRotate() {
  if (!window.__userInteracted) {
    angle += 0.0009;                   // 2026-10-18: slower, calmer drift
    const distance = cameraDistance();
    Graph.cameraPosition({
      x: distance * Math.sin(angle),
      y: distance * cameraElevation(),
      z: distance * Math.cos(angle),
    }, GALAXY_AIM);
  }
  requestAnimationFrame(idleRotate);
})();
document.getElementById('graph').addEventListener('pointerdown', () => { window.__userInteracted = true; clearTimeout(resetTimer); });

// Reset view: glide back to the opening view (the idle orbit's angle, height,
// distance and aim) after spinning, panning, zooming or flying to a star, then
// let the slow drift carry on. Camera only: the open note, selection, chat and
// settings are left as they are. Grabbing the galaxy mid-glide cancels the
// hand-back, so the drift never snaps the camera out from under you.
let resetTimer = null;
const RESET_MS = 900;
function resetGalaxyView() {
  if (!GALAXY_AVAILABLE) return;
  const ms = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : RESET_MS;
  const d = cameraDistance();
  clearTimeout(resetTimer);
  window.__userInteracted = true;                     // hold the drift while the camera glides back
  Graph.cameraPosition({ x: d * Math.sin(angle), y: d * cameraElevation(), z: d * Math.cos(angle) }, GALAXY_AIM, ms);
  resetTimer = setTimeout(() => { window.__userInteracted = false; }, ms + 60);
}
document.addEventListener('keydown', e => {                // secondary shortcut: Home, when not typing
  if (e.key !== 'Home' || e.ctrlKey || e.altKey || e.metaKey) return;
  const t = e.target;
  if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
  e.preventDefault(); resetGalaxyView();
});

function flyTo(node) {
  const distRatio = 1 + (isPlanet(node) ? 170 : 75) / Math.hypot(node.x || 1, node.y || 1, node.z || 1);   // a planet's moons stay in view
  Graph.cameraPosition(
    { x: (node.x || 0) * distRatio, y: (node.y || 0) * distRatio, z: (node.z || 0) * distRatio },
    node,
    1200
  );
}

function highlightNeighbors(nodeId) {
  const neighborIds = new Set([nodeId]);
  GRAPH.links.forEach(l => {
    const s = typeof l.source === 'object' ? l.source.id : l.source;
    const t = typeof l.target === 'object' ? l.target.id : l.target;
    if (s === nodeId) neighborIds.add(t);
    if (t === nodeId) neighborIds.add(s);
  });
  setNodeColors(n => neighborIds.has(n.id) ? starColor(n) : 'rgba(255,255,255,0.12)');
  setTimeout(() => setNodeColors(n => starColor(n)), 4000);
}

function highlightCluster(nodeIds) {
  const idSet = new Set(nodeIds);
  setNodeColors(n => idSet.has(n.id) ? starColor(n) : 'rgba(255,255,255,0.12)');
  return () => setNodeColors(n => starColor(n));
}
