// hud.js -- the J.A.R.V.I.S. emblem (arc-reactor rings, state line, model badge),
// shared by the notes page and the knowledge-map page. Load it right after
// <div id="hud" aria-hidden="true"></div>; each page sets the state and badge
// from what is really happening there.
(function () {
  const el = document.getElementById('hud');
  if (!el || el.firstElementChild) return;
  el.innerHTML = `
  <svg viewBox="-100 -100 200 200">
    <defs>
      <radialGradient id="hudcore"><stop offset="0" stop-color="#e9fdff"/><stop offset="0.35" stop-color="#7feaff"/>
        <stop offset="0.75" stop-color="#1b7a9a" stop-opacity="0.55"/><stop offset="1" stop-color="#0b2a38" stop-opacity="0"/></radialGradient>
    </defs>
    <g class="spin" style="--d:40s"><circle r="92" fill="none" stroke="var(--c)" stroke-opacity="0.55" stroke-width="5" stroke-dasharray="1.2 4.6"/></g>
    <g class="spin rev" style="--d:22s"><circle r="80" fill="none" stroke="var(--c)" stroke-width="3" stroke-dasharray="60 24 14 24 90 40 12 38" stroke-linecap="round"/></g>
    <circle r="71" fill="none" stroke="var(--c)" stroke-opacity="0.25" stroke-width="1"/>
    <g class="spin" style="--d:12s"><circle r="64" fill="none" stroke="var(--c)" stroke-opacity="0.9" stroke-width="1.6" stroke-dasharray="120 30 40 30 80 102"/></g>
    <g class="spin rev" style="--d:7s"><circle r="55" fill="none" stroke="#9ff0ff" stroke-opacity="0.7" stroke-width="4" stroke-dasharray="8 6"/></g>
    <circle r="46" fill="rgba(4,20,28,0.85)" stroke="var(--c)" stroke-opacity="0.5" stroke-width="1"/>
    <circle class="core" r="40" fill="url(#hudcore)" opacity="0.55"/>
    <text class="title" text-anchor="middle" dominant-baseline="middle">J.A.R.V.I.S.</text>
  </svg>
  <div id="hud-state">● ONLINE</div>
  <div id="hud-model" title="the brain answering right now">◆ …</div>
`;
})();
