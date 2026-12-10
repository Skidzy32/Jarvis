// galaxy-cinematic.js -- the cinematic look for galaxy.js. Loaded after it on
// both pages; does nothing unless GALAXY_LOOK is "cinematic". Scenery only:
// which notes or nodes exist, and which are linked, is never touched.
//
//   sky       a painted, layered starfield with parallax, plus a 3D star shell
//   disc      spiral-arm dust and a warm core bulge that scale with the galaxy
//   depth     distance fog, the sun as the light planets are lit by
//   systems   bigger planets for bigger communities, atmospheres, turning rings
//   nebulae   a faint cloud behind each system, and a few far away
//   bridges   one glowing arc per pair of linked systems, with travelling light
//   camera    fits the galaxy to the window (ultrawide included), slow drift
//   bloom     optional glow pass, with a quality setting that steps down by itself
(function cinematic() {
  if (GALAXY_LOOK !== 'cinematic' || !GALAXY_AVAILABLE) return;
  const REDUCED = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  const scene = Graph.scene(), camera = Graph.camera();
  let seed = 11;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const gauss = () => (rnd() + rnd() + rnd() - 1.5) / 1.5;
  const STAR_TEMPS = ['#9bb0ff', '#aabfff', '#cad7ff', '#f2f4ff', '#fff4ea', '#ffe2c0', '#ffd2a1', '#ffc078'];
  const ACCENTS = ['#8ff3ff', '#ffb0c8', '#c9a8ff', '#9dffd8'];
  const col = c => new THREE.Color(c);
  const lerp = (a, b, t) => a + (b - a) * t;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  // ---------- textures (drawn here, no image files) ----------
  const glowTex = makeGlowTexture();
  function haloTexture() {                     // a bright rim: a planet's atmosphere seen edge-on
    const c = document.createElement('canvas'); c.width = c.height = 128;
    const g = c.getContext('2d'), grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
    grad.addColorStop(0, 'rgba(255,255,255,0)'); grad.addColorStop(0.52, 'rgba(255,255,255,0.02)');
    grad.addColorStop(0.66, 'rgba(255,255,255,0.55)'); grad.addColorStop(0.74, 'rgba(255,255,255,0.22)');
    grad.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = grad; g.fillRect(0, 0, 128, 128);
    return new THREE.CanvasTexture(c);
  }
  function nebulaTexture(s) {                  // soft, uneven cloud: many faint puffs, faded at the edge
    const c = document.createElement('canvas'); c.width = c.height = 256;
    const g = c.getContext('2d'); seed = s;
    for (let i = 0; i < 90; i++) {
      const r = 18 + rnd() * 70, x = 128 + gauss() * 62, y = 128 + gauss() * 48;
      const grad = g.createRadialGradient(x, y, 0, x, y, r);
      grad.addColorStop(0, `rgba(255,255,255,${0.05 + rnd() * 0.09})`); grad.addColorStop(1, 'rgba(255,255,255,0)');
      g.fillStyle = grad; g.fillRect(0, 0, 256, 256);
    }
    g.globalCompositeOperation = 'destination-in';
    const mask = g.createRadialGradient(128, 128, 20, 128, 128, 128);
    mask.addColorStop(0, 'rgba(0,0,0,1)'); mask.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = mask; g.fillRect(0, 0, 256, 256);
    return new THREE.CanvasTexture(c);
  }
  const haloTex = haloTexture();
  const nebulaTex = [nebulaTexture(3), nebulaTexture(29), nebulaTexture(71)];

  // ---------- the galaxy's size, and a camera that fits it ----------
  const ext = { R: 260, H: 40 };               // disc radius and thickness of what is shown
  let camDist = 620, targetDist = 620;
  const AIM_DROP = typeof window.GALAXY_AIM_DROP === 'number' ? window.GALAXY_AIM_DROP : 0.07;
  function shown(n) {
    const v = Graph.nodeVisibility && Graph.nodeVisibility();
    return typeof v === 'function' ? v(n) : true;
  }
  function measure() {
    const rs = [], ys = [];
    for (const n of GRAPH.nodes) {
      if (n.x === undefined || !shown(n)) continue;
      rs.push(Math.hypot(n.x, n.z)); ys.push(Math.abs(n.y));
    }
    if (!rs.length) return;
    rs.sort((a, b) => a - b); ys.sort((a, b) => a - b);
    ext.R = Math.max(110, rs[Math.floor(rs.length * 0.95)] + 14);   // a stray far node doesn't shrink the view
    ext.H = ys[Math.floor(ys.length * 0.9)] + 8;
  }
  function elevation() {                       // flatter on a wide window: the disc fills it edge to edge
    const aspect = window.innerWidth / Math.max(1, window.innerHeight);
    return clamp(0.82 / aspect, 0.28, 0.46);
  }
  // A longer lens than the default: less distortion, so the disc spreads across
  // a wide window instead of its near edge running off the bottom.
  camera.fov = 34; camera.updateProjectionMatrix();
  // Fit by where the nodes actually land on screen, from six points around the
  // orbit (so the fit holds as the galaxy turns), keeping clear of the bars.
  const probe = camera.clone(), V = new THREE.Vector3();
  function fitDistance() {
    const pts = GRAPH.nodes.filter(n => n.x !== undefined && shown(n));
    if (!pts.length) return camDist;
    const step = Math.max(1, Math.floor(pts.length / 500));
    probe.fov = camera.fov; probe.aspect = window.innerWidth / Math.max(1, window.innerHeight); probe.updateProjectionMatrix();
    const e = elevation();
    let d = camDist;
    for (let iter = 0; iter < 3; iter++) {
      let need = 0;
      for (let k = 0; k < 6; k++) {
        const a = k * Math.PI / 3;
        probe.position.set(d * Math.sin(a), d * e, d * Math.cos(a));
        probe.lookAt(0, -AIM_DROP * d, 0); probe.updateMatrixWorld();
        const xs = [], ys = [];
        for (let i = 0; i < pts.length; i += step) { V.set(pts[i].x, pts[i].y, pts[i].z).project(probe); xs.push(Math.abs(V.x)); ys.push(Math.abs(V.y)); }
        xs.sort((p, q) => p - q); ys.sort((p, q) => p - q);
        const q = Math.floor(xs.length * 0.97);
        need = Math.max(need, xs[q] / 0.9, ys[q] / 0.8);
      }
      d *= clamp(need, 0.5, 2);
    }
    return clamp(d, 150, 4000);
  }
  let t0 = performance.now();
  GALAXY_FX.elevation = elevation;
  GALAXY_FX.cameraDistance = () => camDist * (REDUCED ? 1 : 1 + 0.035 * Math.sin((performance.now() - t0) / 19000));
  try { Graph.controls().maxDistance = 4200; } catch (e) {}

  // ---------- depth: fog and the sun's light ----------
  scene.fog = new THREE.FogExp2(0x02040b, 0.0006);
  try {
    scene.children.forEach(o => {
      if (o.isAmbientLight) o.intensity *= 0.32;
      if (o.isDirectionalLight) o.intensity *= 0.3;
    });
  } catch (e) {}
  const sunLight = new THREE.PointLight(0xffe0b0, 2.2, 0, 0);
  scene.add(sunLight);

  // ---------- the sky behind (2D, layered, parallax) ----------
  const sky = (function () {
    const canvas = document.getElementById('starfield');
    if (!canvas) return { draw() {} };
    const ctx = canvas.getContext('2d');
    let W = 1, H = 1, dpr = 1, base = null, layers = [], twinkles = [];
    function starColor() { return rnd() < 0.08 ? ACCENTS[Math.floor(rnd() * ACCENTS.length)] : STAR_TEMPS[Math.floor(rnd() * STAR_TEMPS.length)]; }
    function layer(count, rMin, rMax, aMin, aMax, glow, parallax) {
      const c = document.createElement('canvas'); c.width = W; c.height = H;
      const g = c.getContext('2d');
      for (let i = 0; i < count; i++) {
        const x = rnd() * W, y = rnd() * H, r = (rMin + rnd() * (rMax - rMin)) * dpr, a = aMin + rnd() * (aMax - aMin);
        const cc = starColor();
        if (glow) {
          const gr = g.createRadialGradient(x, y, 0, x, y, r * 4);
          gr.addColorStop(0, cc); gr.addColorStop(0.25, cc + '55'); gr.addColorStop(1, cc + '00');
          g.globalAlpha = a * 0.55; g.fillStyle = gr; g.fillRect(x - r * 4, y - r * 4, r * 8, r * 8);
          if (rnd() < 0.18) {                // a few with a fine cross-glint
            g.globalAlpha = a * 0.4; g.strokeStyle = cc; g.lineWidth = 0.6 * dpr;
            g.beginPath(); g.moveTo(x - r * 7, y); g.lineTo(x + r * 7, y); g.moveTo(x, y - r * 7); g.lineTo(x, y + r * 7); g.stroke();
          }
        }
        g.globalAlpha = a; g.fillStyle = cc; g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill();
      }
      return { canvas: c, parallax };
    }
    function build() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = Math.round(window.innerWidth * dpr); H = Math.round(window.innerHeight * dpr);
      canvas.width = W; canvas.height = H;
      canvas.style.width = window.innerWidth + 'px'; canvas.style.height = window.innerHeight + 'px';
      seed = 97;
      base = document.createElement('canvas'); base.width = W; base.height = H;
      const g = base.getContext('2d');
      const v = g.createRadialGradient(W * 0.5, H * 0.45, 0, W * 0.5, H * 0.45, Math.hypot(W, H) * 0.6);
      v.addColorStop(0, '#0a1024'); v.addColorStop(0.55, '#04060f'); v.addColorStop(1, '#000000');
      g.fillStyle = v; g.fillRect(0, 0, W, H);
      g.save(); g.translate(W * 0.5, H * 0.42); g.rotate(-0.22); g.scale(1, 0.16);   // a faint band of the far galaxy
      const band = g.createRadialGradient(0, 0, 0, 0, 0, W * 0.62);
      band.addColorStop(0, 'rgba(120,110,190,0.16)'); band.addColorStop(0.5, 'rgba(70,90,160,0.07)'); band.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = band; g.fillRect(-W, -W, W * 2, W * 2); g.restore();
      const area = (W * H) / (dpr * dpr * 1e6);                   // star counts follow the window's size
      layers = [layer(Math.round(900 * area), 0.25, 0.7, 0.25, 0.65, false, 0.05),
                layer(Math.round(320 * area), 0.45, 1.1, 0.45, 0.9, false, 0.12),
                layer(Math.round(70 * area), 0.8, 1.7, 0.7, 1, true, 0.22)];
      twinkles = Array.from({ length: Math.round(70 * area) }, () => ({
        x: rnd(), y: rnd(), r: 0.6 + rnd() * 1.1, c: starColor(), ph: rnd() * 6.28, sp: 0.4 + rnd() * 1.2 }));
    }
    build();
    window.addEventListener('resize', () => requestAnimationFrame(build));
    function draw(now) {
      if (W < 2 || H < 2 || !layers.length || !layers[0].canvas.width) { if (window.innerWidth > 1 && window.innerHeight > 1) build(); return; }
      const p = camera.position, az = Math.atan2(p.x, p.z), el = Math.atan2(p.y, Math.hypot(p.x, p.z));
      ctx.globalAlpha = 1; ctx.drawImage(base, 0, 0);
      for (const L of layers) {
        let ox = (-(az / (Math.PI * 2)) * W * L.parallax * 4) % W; if (ox > 0) ox -= W;
        const oy = (el - 0.35) * H * L.parallax * 0.6;
        ctx.drawImage(L.canvas, ox, oy); ctx.drawImage(L.canvas, ox + W, oy);
      }
      if (!REDUCED) for (const s of twinkles) {
        const a = 0.35 + 0.65 * Math.max(0, Math.sin(now / 1000 * s.sp + s.ph));
        ctx.globalAlpha = a; ctx.fillStyle = s.c;
        ctx.beginPath(); ctx.arc(s.x * W, s.y * H, s.r * dpr, 0, Math.PI * 2); ctx.fill();
      }
      ctx.globalAlpha = 1;
    }
    return { draw };
  })();

  // ---------- a 3D shell of distant stars: real parallax as the view turns ----------
  function pointsLayer(count, placer, size, opacity, fog) {
    const pos = new Float32Array(count * 3), cols = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      const [x, y, z, c] = placer(i);
      pos[i * 3] = x; pos[i * 3 + 1] = y; pos[i * 3 + 2] = z;
      cols[i * 3] = c.r; cols[i * 3 + 1] = c.g; cols[i * 3 + 2] = c.b;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.BufferAttribute(cols, 3));
    const p = new THREE.Points(geo, new THREE.PointsMaterial({ size, map: glowTex, vertexColors: true, transparent: true, opacity,
                                                               blending: THREE.AdditiveBlending, depthWrite: false, fog }));
    p.raycast = () => {};
    return p;
  }
  seed = 5;
  const shellStar = () => {
    const u = rnd() * 2 - 1, th = rnd() * Math.PI * 2, r = 2600 + rnd() * 1400, s = Math.sqrt(1 - u * u);
    const c = col(rnd() < 0.1 ? ACCENTS[Math.floor(rnd() * ACCENTS.length)] : STAR_TEMPS[Math.floor(rnd() * STAR_TEMPS.length)]);
    return [r * s * Math.cos(th), r * u * 0.7, r * s * Math.sin(th), c.multiplyScalar(0.55 + rnd() * 0.45)];
  };
  scene.add(pointsLayer(2400, shellStar, 9, 0.85, false));
  scene.add(pointsLayer(420, shellStar, 22, 0.9, false));

  // ---------- the disc: spiral dust and a warm core, in unit size (scaled to the galaxy) ----------
  const disc = new THREE.Group();
  seed = 23;
  const ARMS = 4;
  const armDust = i => {
    const t = rnd(), r = 0.06 + Math.pow(t, 0.8) * 1.02, arm = i % ARMS;
    const a = arm * (Math.PI * 2 / ARMS) + r * 3.4 + gauss() * 0.32;
    const spread = 0.05 + 0.04 * r;
    const inner = col('#ffd9a8'), outer = col(rnd() < 0.5 ? '#9fb8ff' : '#c8b6ff');
    let c = inner.lerp(outer, clamp(r * 1.1, 0, 1));
    if (rnd() < 0.12) c = col(ACCENTS[Math.floor(rnd() * ACCENTS.length)]);
    return [r * Math.cos(a) + gauss() * spread, gauss() * (0.03 * (1.1 - r) + 0.012), r * Math.sin(a) + gauss() * spread,
            c.multiplyScalar(0.35 + rnd() * 0.65)];
  };
  const bulge = () => {
    const r = Math.pow(rnd(), 1.8) * 0.26, a = rnd() * Math.PI * 2;
    return [r * Math.cos(a), gauss() * 0.05 * (1 - r * 2), r * Math.sin(a), col(rnd() < 0.5 ? '#ffcf8a' : '#fff0d8').multiplyScalar(0.4 + rnd() * 0.6)];
  };
  const fineDust = pointsLayer(6500, armDust, 0.0062, 0.9, true);
  const brightDust = pointsLayer(700, armDust, 0.014, 0.95, true);
  const coreDust = pointsLayer(1500, bulge, 0.008, 0.9, true);
  // PointsMaterial sizes are in world units: they follow the disc's scale below.
  const dustLayers = [[fineDust, 0.0062], [brightDust, 0.014], [coreDust, 0.008]];
  disc.add(fineDust, brightDust, coreDust);
  scene.add(disc);
  const coreGlow = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: '#ff9e5a', transparent: true, opacity: 0.14,
                                                                 blending: THREE.AdditiveBlending, depthWrite: false }));
  coreGlow.raycast = () => {};
  scene.add(coreGlow);

  // ---------- the central star: granular golden surface, darker at the limb, soft corona ----------
  const sun = (function () {
    if (typeof SUN_GROUP !== 'undefined' && SUN_GROUP) SUN_GROUP.visible = false;   // the classic sun steps aside
    const R0 = 10, group = new THREE.Group();
    // Surface: warm gold, fine granulation (bright cells, darker lanes) and a few faint spots.
    const c = document.createElement('canvas'); c.width = 512; c.height = 256;
    const g = c.getContext('2d');
    const base = g.createLinearGradient(0, 0, 0, 256);
    base.addColorStop(0, '#f7b24a'); base.addColorStop(0.5, '#ffd27a'); base.addColorStop(1, '#f7b24a');
    g.fillStyle = base; g.fillRect(0, 0, 512, 256);
    seed = 41;
    for (let i = 0; i < 60; i++) {                 // broad, gentle mottling
      const x = rnd() * 512, y = rnd() * 256, r = 20 + rnd() * 50, light = rnd() < 0.5;
      const gr = g.createRadialGradient(x, y, 0, x, y, r);
      gr.addColorStop(0, light ? 'rgba(255,240,200,0.12)' : 'rgba(200,100,20,0.1)'); gr.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = gr; g.fillRect(x - r, y - r, 2 * r, 2 * r);
    }
    for (let i = 0; i < 16000; i++) {              // fine granulation: small bright cells, darker lanes
      const x = rnd() * 512, y = rnd() * 256, r = 0.8 + rnd() * 1.8, light = rnd() < 0.55;
      const gr = g.createRadialGradient(x, y, 0, x, y, r);
      gr.addColorStop(0, light ? 'rgba(255,244,205,0.22)' : 'rgba(170,80,10,0.14)'); gr.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = gr; g.fillRect(x - r, y - r, 2 * r, 2 * r);
    }
    for (let i = 0; i < 4; i++) {
      const x = 60 + rnd() * 392, y = 80 + rnd() * 96, r = 3 + rnd() * 4;
      const gr = g.createRadialGradient(x, y, 0, x, y, r * 2.2);
      gr.addColorStop(0, 'rgba(90,30,0,0.45)'); gr.addColorStop(0.45, 'rgba(150,60,5,0.22)'); gr.addColorStop(1, 'rgba(0,0,0,0)');
      g.fillStyle = gr; g.fillRect(x - 3 * r, y - 3 * r, 6 * r, 6 * r);
    }
    const tex = new THREE.CanvasTexture(c); tex.wrapS = THREE.RepeatWrapping;
    const surface = new THREE.ShaderMaterial({
      uniforms: { map: { value: tex }, t: { value: 0 } },
      vertexShader: 'varying vec2 vUv; varying vec3 vN; varying vec3 vV;' +
        'void main() { vUv = uv; vec4 mv = modelViewMatrix * vec4(position, 1.0); vN = normalize(normalMatrix * normal);' +
        ' vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }',
      fragmentShader: 'uniform sampler2D map; uniform float t; varying vec2 vUv; varying vec3 vN; varying vec3 vV;' +
        'void main() { vec3 a = texture2D(map, vUv + vec2(t, 0.0)).rgb; vec3 b = texture2D(map, vUv * 1.7 + vec2(-t * 1.3, 0.11)).rgb;' +
        ' vec3 c = mix(a, b, 0.35); float mu = clamp(dot(normalize(vN), normalize(vV)), 0.0, 1.0);' +
        ' float limb = 0.4 + 0.6 * pow(mu, 0.6);' +                // darker towards the edge, as a real star is
        ' vec3 col = c * limb * vec3(1.0, 0.95, 0.86) * 1.02;' +
        ' col += vec3(1.0, 0.55, 0.16) * pow(1.0 - mu, 3.0) * 0.4;' +  // a thin glowing rim (the chromosphere)
        ' gl_FragColor = vec4(min(col, vec3(0.98)), 1.0); }',
    });
    const ball = new THREE.Mesh(new THREE.SphereGeometry(R0, 64, 48), surface);
    ball.raycast = () => {};
    group.add(ball);
    // Corona: a soft warm inner glow, and a faint outer one with fine streamers, turning slowly.
    // the inner corona's own falloff: bright at the surface, fading slowly (the generic glow fades too fast)
    const cc = document.createElement('canvas'); cc.width = cc.height = 256;
    const cg = cc.getContext('2d'), cgr = cg.createRadialGradient(128, 128, 0, 128, 128, 128);
    cgr.addColorStop(0, 'rgba(255,255,255,1)'); cgr.addColorStop(0.2, 'rgba(255,255,255,0.75)');
    cgr.addColorStop(0.32, 'rgba(255,255,255,0.32)'); cgr.addColorStop(0.55, 'rgba(255,255,255,0.1)'); cgr.addColorStop(1, 'rgba(255,255,255,0)');
    cg.fillStyle = cgr; cg.fillRect(0, 0, 256, 256);
    const inner = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(cc), color: '#ffb54f', transparent: true, opacity: 0.72,
                                                               blending: THREE.AdditiveBlending, depthWrite: false, fog: false }));
    inner.scale.set(R0 * 6.2, R0 * 6.2, 1); inner.raycast = () => {};
    const rc = document.createElement('canvas'); rc.width = rc.height = 512;
    const rg = rc.getContext('2d'); rg.translate(256, 256);
    for (let i = 0; i < 150; i++) {
      const a = rnd() * Math.PI * 2, len = 120 + rnd() * 130, w = 0.6 + rnd() * 2.4;
      const gr = rg.createLinearGradient(0, 0, Math.cos(a) * len, Math.sin(a) * len);
      gr.addColorStop(0, 'rgba(255,255,255,0)'); gr.addColorStop(0.3, `rgba(255,255,255,${0.12 + rnd() * 0.18})`); gr.addColorStop(1, 'rgba(255,255,255,0)');
      rg.strokeStyle = gr; rg.lineWidth = w; rg.beginPath(); rg.moveTo(0, 0); rg.lineTo(Math.cos(a) * len, Math.sin(a) * len); rg.stroke();
    }
    rg.globalCompositeOperation = 'destination-in';
    const fade = rg.createRadialGradient(0, 0, 30, 0, 0, 256);
    fade.addColorStop(0, 'rgba(0,0,0,1)'); fade.addColorStop(1, 'rgba(0,0,0,0)');
    rg.fillStyle = fade; rg.fillRect(-256, -256, 512, 512);
    const outer = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(rc), color: '#ffbe6a', transparent: true, opacity: 0.5,
                                                               blending: THREE.AdditiveBlending, depthWrite: false, fog: false }));
    outer.scale.set(R0 * 10, R0 * 10, 1); outer.raycast = () => {};
    group.add(inner, outer);
    scene.add(group);
    return {
      tick(dt) {
        group.scale.setScalar(clamp(ext.R / 200, 1.25, 3));   // the central star: always the largest body, at any size of galaxy
        if (REDUCED) return;
        surface.uniforms.t.value = (surface.uniforms.t.value + dt * 0.0000035) % 1;
        outer.material.rotation += dt * 0.000012;
      },
    };
  })();

  // ---------- nebulae ----------
  const neb = new Map();                       // cluster key -> { sprite, base }
  const farNebulae = [];
  [['#2b2160', -0.6, 0.25], ['#14404f', 2.1, -0.18], ['#40193a', 3.9, 0.12], ['#1c2a5c', 5.2, -0.3]].forEach(([c, a, y], i) => {
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: nebulaTex[i % 3], color: c, transparent: true, opacity: 0.85,
                                                           blending: THREE.AdditiveBlending, depthWrite: false, fog: false }));
    s.position.set(2100 * Math.cos(a), 2100 * y, 2100 * Math.sin(a));
    s.scale.set(2600, 2600, 1); s.raycast = () => {};
    scene.add(s); farNebulae.push(s);
  });

  // ---------- systems: planets sized by their community, atmospheres, rings ----------
  // Coloured star cores (not near-white) and softer glows: with bloom on top, a system keeps its hue.
  GLOW.CORE_WHITE = 0.3; GLOW.OPACITY = 0.38; GLOW.SIZE = 16; GLOW.PLANET_SIZE = 50;
  const rings = [], planetLabels = new Map();
  let hiddenKeys = new Set();           // systems the map hides from the galaxy view (display only)
  function members() {
    const m = new Map();
    for (const [, k] of CLUSTERS.key) m.set(k, (m.get(k) || 0) + 1);
    return m;
  }
  let memberCount = members();
  GALAXY_FX.decorate = (n, group, parts) => {
    if (parts.glow) parts.glow.material.fog = true;
    if (!parts.planet) return;
    const k = 'p' + n.id, m = memberCount.get(k) || 1;
    const s = clamp(0.62 + 0.11 * Math.sqrt(m), 0.72, 1.7);
    parts.core.material.emissive = col(parts.color).multiplyScalar(0.1);
    parts.core.material.shininess = 34;
    const halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: haloTex, color: col(parts.color).lerp(col('#ffffff'), 0.35),
                                                              transparent: true, opacity: 0.5, blending: THREE.AdditiveBlending, depthWrite: false }));
    halo.scale.set(23, 23, 1); halo.raycast = () => {};
    group.add(halo);
    for (const c of group.children) {
      if (c.userData.isLabel) { c.position.y = -14 * s - 2; c.material.fog = false; c.material.opacity = 0.82; planetLabels.set(n.id, c); continue; }
      c.scale.multiplyScalar(s);
      if (c.geometry && c.geometry.type === 'RingGeometry') { c.material.opacity = 0.32; rings.push(c); }
    }
    labelBudget();
  };
  // Many communities: name only the biggest; the rest show their name when pointed at.
  const NAMED_SYSTEMS = 14;
  let hovered = null, named = null;
  function namedPlanets() {             // ids of the planets whose name is always shown
    if (!named) {
      const ranked = GRAPH.nodes.filter(isPlanet).sort((a, b) => (memberCount.get('p' + b.id) || 0) - (memberCount.get('p' + a.id) || 0));
      named = new Set(ranked.slice(0, NAMED_SYSTEMS).map(p => p.id));
    }
    return named;
  }
  function labelBudget() {
    const keep = namedPlanets();
    for (const [id, s] of planetLabels) s.visible = keep.has(id) || id === hovered;
  }
  try {
    Graph.onNodeHover(n => { hovered = n && isPlanet(n) ? n.id : null; labelBudget(); document.body.style.cursor = n ? 'pointer' : ''; });
  } catch (e) {}

  // Links: within a system, a soft thread; members to their planet, barely there
  // (the cluster reads as a family, not a spider); between systems, the bridges
  // below do the talking and single links stay faint until something is chosen.
  Graph.linkColor(l => {
    const a = CLUSTERS.key.get(endId(l.source));
    if (l.orbit) return hexToRgba(clusterColor(a), 0.12);
    if (sameCluster(l)) return hexToRgba(clusterColor(a), 0.3);
    const b = CLUSTERS.key.get(endId(l.target));
    return a && b && a[0] === 'p' && b[0] === 'p' ? 'rgba(170,190,255,0.05)'   // a bridge carries it
                                                   : 'rgba(180,200,255,0.16)';
  });

  // ---------- bridges between systems ----------
  const SEG = 40;
  let bridges = [], bridgeLines = null, motes = null;
  function buildBridges() {
    if (bridgeLines) { scene.remove(bridgeLines); bridgeLines.geometry.dispose(); }
    if (motes) { scene.remove(motes); motes.geometry.dispose(); }
    const pairs = new Map();
    for (const l of GRAPH.links) {
      if (l.orbit) continue;
      const a = CLUSTERS.key.get(endId(l.source)), b = CLUSTERS.key.get(endId(l.target));
      if (!a || !b || a === b || a[0] !== 'p' || b[0] !== 'p') continue;
      const k = a < b ? a + '|' + b : b + '|' + a;
      pairs.set(k, (pairs.get(k) || 0) + 1);
    }
    const top = [...pairs.entries()].sort((x, y) => y[1] - x[1]).slice(0, 48);
    const maxC = top.length ? top[0][1] : 1;
    bridges = top.map(([k, c]) => {
      const [a, b] = k.split('|');
      const w = 0.3 + 0.7 * Math.log(1 + c) / Math.log(1 + maxC);
      return { a, b, pa: CLUSTERS.byId.get(keyId(a)), pb: CLUSTERS.byId.get(keyId(b)), count: c, w,
               ca: col(clusterColor(a)), cb: col(clusterColor(b)), dim: 1, dimTarget: hiddenKeys.has(a) || hiddenKeys.has(b) ? 0 : 1,
               motes: Array.from({ length: 1 + Math.round(3 * w) }, (_, i) => ({ t: (i + rnd()) / (1 + Math.round(3 * w)), dir: i % 2 ? -1 : 1 })) };
    }).filter(b => b.pa && b.pb);
    const verts = bridges.length * SEG * 2;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(verts * 3), 3));
    g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(verts * 3), 3));
    bridgeLines = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.9,
                                                                          blending: THREE.AdditiveBlending, depthWrite: false }));
    bridgeLines.raycast = () => {}; bridgeLines.frustumCulled = false;
    scene.add(bridgeLines);
    const mc = bridges.reduce((s, b) => s + b.motes.length, 0);
    const mg = new THREE.BufferGeometry();
    mg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(mc * 3), 3));
    mg.setAttribute('color', new THREE.BufferAttribute(new Float32Array(mc * 3), 3));
    motes = new THREE.Points(mg, new THREE.PointsMaterial({ size: 9, map: glowTex, vertexColors: true, transparent: true, opacity: 1,
                                                            blending: THREE.AdditiveBlending, depthWrite: false }));
    motes.raycast = () => {}; motes.frustumCulled = false;
    scene.add(motes);
  }
  const P = new THREE.Vector3(), C = new THREE.Color();
  function curvePoint(b, t, out) {             // a gentle arc, lifted above the disc
    const ax = b.pa.x || 0, ay = b.pa.y || 0, az = b.pa.z || 0, bx = b.pb.x || 0, by = b.pb.y || 0, bz = b.pb.z || 0;
    const mx = (ax + bx) / 2, mz = (az + bz) / 2, d = Math.hypot(bx - ax, by - ay, bz - az);
    const ml = Math.hypot(mx, mz) || 1;
    const cx = mx + mx / ml * d * 0.1, cy = (ay + by) / 2 + d * 0.2, cz = mz + mz / ml * d * 0.1;
    const u = 1 - t;
    return out.set(u * u * ax + 2 * u * t * cx + t * t * bx, u * u * ay + 2 * u * t * cy + t * t * by, u * u * az + 2 * u * t * cz + t * t * bz);
  }
  function drawBridges(dt) {
    if (!bridgeLines) return;
    const pos = bridgeLines.geometry.attributes.position.array, cs = bridgeLines.geometry.attributes.color.array;
    let i = 0;
    for (const b of bridges) {
      b.dim = lerp(b.dim, b.dimTarget, 0.06);
      for (let s = 0; s < SEG; s++) {
        for (const t of [s / SEG, (s + 1) / SEG]) {
          curvePoint(b, t, P);
          const k = (0.22 + 0.78 * Math.sin(Math.PI * t)) * b.w * b.dim * 0.55;
          C.copy(b.ca).lerp(b.cb, t).multiplyScalar(k);
          pos[i * 3] = P.x; pos[i * 3 + 1] = P.y; pos[i * 3 + 2] = P.z;
          cs[i * 3] = C.r; cs[i * 3 + 1] = C.g; cs[i * 3 + 2] = C.b; i++;
        }
      }
    }
    bridgeLines.geometry.attributes.position.needsUpdate = true;
    bridgeLines.geometry.attributes.color.needsUpdate = true;
    const mp = motes.geometry.attributes.position.array, mcs = motes.geometry.attributes.color.array;
    let j = 0;
    for (const b of bridges) for (const m of b.motes) {
      if (!REDUCED) m.t = (m.t + m.dir * dt * 0.00007 * (0.6 + b.w) + 1) % 1;
      curvePoint(b, m.t, P);
      const k = Math.sin(Math.PI * m.t) * b.dim;
      C.copy(b.ca).lerp(b.cb, m.t).lerp(col('#ffffff'), 0.3).multiplyScalar(k);
      mp[j * 3] = P.x; mp[j * 3 + 1] = P.y; mp[j * 3 + 2] = P.z;
      mcs[j * 3] = C.r; mcs[j * 3 + 1] = C.g; mcs[j * 3 + 2] = C.b; j++;
    }
    motes.geometry.attributes.position.needsUpdate = true;
    motes.geometry.attributes.color.needsUpdate = true;
  }

  // ---------- system nebulae follow their systems ----------
  function syncNebulae() {
    const sums = new Map();
    for (const n of GRAPH.nodes) {
      const k = CLUSTERS.key.get(n.id);
      if (!k || k[0] !== 'p' || n.x === undefined) continue;
      const s = sums.get(k) || { x: 0, y: 0, z: 0, n: 0, pts: [] };
      s.x += n.x; s.y += n.y; s.z += n.z; s.n++; s.pts.push(n);
      sums.set(k, s);
    }
    for (const [k, s] of sums) {
      let e = neb.get(k);
      if (!e) {
        const h = hashString(k);
        const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: nebulaTex[h % 3], color: clusterColor(k), transparent: true, opacity: 0,
                                                                    blending: THREE.AdditiveBlending, depthWrite: false }));
        sprite.material.rotation = (h % 628) / 100; sprite.raycast = () => {};
        scene.add(sprite);
        e = { sprite, base: 0.1 + 0.12 * Math.min(1, s.n / 30), dim: 1, dimTarget: hiddenKeys.has(k) ? 0 : 1, spin: ((h % 7) - 3) * 0.00002 };
        neb.set(k, e);
      }
      const cx = s.x / s.n, cy = s.y / s.n, cz = s.z / s.n;
      let r = 0;
      for (const p of s.pts) r = Math.max(r, Math.hypot(p.x - cx, p.y - cy, p.z - cz));
      e.sprite.position.set(cx, cy - 4, cz);
      const size = Math.min(r * 2.4 + 60, 150 + Math.sqrt(s.n) * 38);   // a small, scattered system gets a small cloud
      e.sprite.scale.set(size, size, 1);
      e.sprite.material.color.set(clusterColor(k));
    }
    for (const [k, e] of neb) if (!sums.has(k)) { scene.remove(e.sprite); neb.delete(k); }
  }

  // ---------- focus: a system comes forward, the rest recede ----------
  function focus(key) {
    perf.quietUntil = performance.now() + 6000;
    const gone = k => !key && hiddenKeys.has(k);   // systems hidden from the galaxy view (a display filter)
    for (const b of bridges) b.dimTarget = gone(b.a) || gone(b.b) ? 0 : !key || b.a === key || b.b === key ? 1 : 0.12;
    for (const [k, e] of neb) e.dimTarget = gone(k) ? 0 : !key || k === key ? 1 : 0.22;
    focusKey = key;
  }
  function setHidden(keys) { hiddenKeys = new Set(keys); focus(focusKey); }
  let focusKey = null;

  // ---------- data changes (a note added, another dataset) ----------
  GALAXY_FX.onData.push(() => { memberCount = members(); named = null; planetLabels.clear(); rings.length = 0; buildBridges(); });
  buildBridges();

  // ---------- bloom (glow pass) and quality ----------
  // Glow: "off" (the default), "soft" (luminous colour, crisp cores, a gentle halo)
  // or "rich" (more). Each is a bloom setting; the frame-rate guard steps rich -> soft -> off.
  const QUALITIES = ['off', 'soft', 'rich'];
  const BLOOM = { soft: { strength: 0.36, radius: 0.28, threshold: 0.74 },
                  rich: { strength: 0.58, radius: 0.4, threshold: 0.64 } };
  const GLOW_KEY = 'jarvis.galaxy.glow';
  let quality = (() => {
    const q = new URLSearchParams(location.search).get('quality');
    if (QUALITIES.includes(q)) return q;
    try { const s = localStorage.getItem(GLOW_KEY); if (QUALITIES.includes(s)) return s; } catch (e) {}
    return 'off';
  })();
  let bloom = null, bloomState = 'idle';
  function loadScript(src) {
    return new Promise((ok, fail) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = fail; document.head.appendChild(s); });
  }
  async function ensureBloom() {
    if (bloom || bloomState !== 'idle') return;
    bloomState = 'loading';
    const base = 'https://unpkg.com/three@0.128.0/examples/js/';
    try {
      for (const f of ['shaders/CopyShader.js', 'shaders/LuminosityHighPassShader.js', 'postprocessing/EffectComposer.js',
                       'postprocessing/RenderPass.js', 'postprocessing/ShaderPass.js', 'postprocessing/UnrealBloomPass.js']) {
        await loadScript(base + f);
      }
      const composer = Graph.postProcessingComposer();
      bloom = new THREE.UnrealBloomPass(new THREE.Vector2(window.innerWidth, window.innerHeight), BLOOM.soft.strength,
                                        BLOOM.soft.radius, BLOOM.soft.threshold);
      composer.addPass(bloom);
      // The blur writes full opacity everywhere, which would hide the painted sky
      // behind the canvas: give the frame back its transparency (dark = see-through).
      composer.addPass(new THREE.ShaderPass({
        uniforms: { tDiffuse: { value: null } },
        vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
        fragmentShader: 'uniform sampler2D tDiffuse; varying vec2 vUv; void main() { vec4 c = texture2D(tDiffuse, vUv);' +
                        ' gl_FragColor = vec4(c.rgb, clamp(max(c.r, max(c.g, c.b)) * 1.15, 0.0, 1.0)); }',
      }));
      bloomState = 'ready';
      applyQuality();
    } catch (e) {
      bloomState = 'failed';                   // no glow pass (offline, blocked): everything else is unchanged
      console.info('Galaxy: bloom unavailable, carrying on without it.', e && e.message);
    }
  }
  function applyQuality() {
    const dpr = window.devicePixelRatio || 1;
    try { Graph.renderer().setPixelRatio(Math.min(dpr, 2)); } catch (e) {}
    if (quality !== 'off') ensureBloom();
    if (bloom) {
      bloom.enabled = quality !== 'off';
      const b = BLOOM[quality] || BLOOM.soft;
      bloom.strength = b.strength; bloom.radius = b.radius; bloom.threshold = b.threshold;
    }
  }
  function setQuality(q, remember = true) {
    if (!QUALITIES.includes(q)) return;
    quality = q;
    if (remember) { try { localStorage.setItem(GLOW_KEY, q); } catch (e) {} }
    applyQuality();
    for (const fn of qualityListeners) fn(q);
  }
  const qualityListeners = [];

  // Frame-rate guard: learn what this screen normally manages, then step the
  // quality down if the galaxy can't keep up (never back up on its own).
  // A fly-in or a hidden tab is a passing dip, not a slow machine: those windows don't count.
  const perf = { frames: 0, since: performance.now(), baseline: 0, slow: 0, fps: 0, quietUntil: 0 };
  function watchFrames(now) {
    perf.frames++;
    const span = now - perf.since;
    if (span < (perf.baseline ? 3000 : 2000)) return;
    perf.fps = perf.frames * 1000 / span; perf.frames = 0; perf.since = now;
    if (!perf.baseline) { perf.baseline = clamp(perf.fps, 24, 240); applyQuality(); return; }
    if (document.hidden || now < perf.quietUntil) { perf.slow = 0; return; }
    perf.slow = perf.fps < perf.baseline * 0.7 ? perf.slow + 1 : 0;
    if (perf.slow >= 3 && quality !== 'off') {
      perf.slow = 0;
      setQuality(QUALITIES[QUALITIES.indexOf(quality) - 1], false);
      console.info('Galaxy: frame rate low, quality now', quality);
    }
  }

  // ---------- the frame loop ----------
  let last = performance.now(), frame = 0;
  (function loop(now) {
    requestAnimationFrame(loop);
    const dt = Math.min(64, now - last); last = now; frame++;
    watchFrames(now);
    if (frame % 20 === 1) { measure(); targetDist = fitDistance(); }
    camDist = lerp(camDist, targetDist, 0.025);
    GALAXY_AIM.y = -AIM_DROP * camDist;
    if (scene.fog) scene.fog.density = 0.4 / Math.max(300, camDist);
    const R = ext.R * 1.12;
    disc.scale.set(R, R * 0.9, R);
    for (const [p, size] of dustLayers) p.material.size = size * R;
    if (!REDUCED) disc.rotation.y += dt * 0.0000045;
    coreGlow.scale.set(R * 0.62, R * 0.62, 1);
    if (frame % 6 === 1) syncNebulae();
    for (const [, e] of neb) {
      e.dim = lerp(e.dim, e.dimTarget, 0.05);
      e.sprite.material.opacity = e.base * e.dim;
      if (!REDUCED) e.sprite.material.rotation += e.spin * dt;
    }
    if (!REDUCED) for (const r of rings) r.rotation.z += dt * 0.00006;
    drawBridges(dt);
    sun.tick(dt);
    sky.draw(now);
  })(performance.now());

  window.GALAXY_CINEMATIC = {
    focus, setQuality, quality: () => quality, namedPlanets, setHidden, onQuality: fn => qualityListeners.push(fn),
    extent: () => ({ ...ext, distance: camDist }), fps: () => Math.round(perf.fps), bloom: () => bloomState,
  };
})();
