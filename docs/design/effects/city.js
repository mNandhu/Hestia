// The README hero: a side-on night street with depth. Skyline behind, a row of shops (the services), the street,
// lamps and a railing in front. Draft still; uses effects.html's buffer (put, glow, flushFx) and walker.js for her.
function city() {
  S = 2;
  const GW = 440, GH = 200, W = GW * S, Hh = GH * S;
  Object.assign(stage.style, { width: W + 'px', height: Hh + 'px' });
  makeFx(W, Hh);
  const R = rng(1203);
  const C = {
    sky: ['#0d0e14', '#101119', '#13151e', '#171923'], star: '#ecedf0', star2: '#7d818d', moon: '#e8eaf0', moonS: '#b9bdc9',
    far: '#1a1c27', farHi: '#20232f', farWin: '#6b5523', mid: '#22253180', midC: '#222531', midHi: '#2b2f3d', midWin: '#9a7420',
    rim: '#566aa8', ink: '#0b0c10', lit: '#ffd866', litH: '#fff1b8', litS: '#e8a317', dark: '#141620', darkS: '#1c1f2a',
    walk: '#2a2c36', walkJ: '#22242c', curb: '#3b3e4a', cob: '#23252e', cobH: '#2c2f3a', cobJ: '#1b1d24',
    iron: '#0e0f14', ironH: '#2a2d3a', glass: '#1a2030', wood: '#4a3b38', woodS: '#362b29', woodH: '#5e4b46',
  };
  // a 3x5 pixel font for the signs
  const FONT = {
    a: ['...', '.##', '#.#', '#.#', '.##'], c: ['...', '.##', '#..', '#..', '.##'], e: ['...', '.#.', '###', '#..', '.##'], f: ['.##', '#..', '##.', '#..', '#..'],
    h: ['#..', '#..', '##.', '#.#', '#.#'], n: ['...', '##.', '#.#', '#.#', '#.#'], i: ['.#.', '...', '.#.', '.#.', '.#.'], l: ['#..', '#..', '#..', '#..', '.#.'], m: ['.....', '####.', '#.#.#', '#.#.#', '#.#.#'],
    o: ['...', '.#.', '#.#', '#.#', '.#.'], p: ['...', '##.', '#.#', '##.', '#..'], r: ['...', '#.#', '##.', '#..', '#..'], s: ['...', '.##', '##.', '..#', '##.'],
    t: ['.#.', '###', '.#.', '.#.', '.##'], u: ['...', '#.#', '#.#', '#.#', '.##'], w: ['.....', '#...#', '#.#.#', '#.#.#', '.#.#.'], y: ['...', '#.#', '#.#', '.##', '##.'],
  };
  const tw_ = str => [...str].reduce((a, ch) => a + (FONT[ch] || FONT.o)[0].length + 1, -1);
  const text = (str, x, y, c) => { let cx = x; for (const ch of str) { const g = FONT[ch] || FONT.o; g.forEach((r, dy) => [...r].forEach((p, dx) => p === '#' && put(cx + dx, y + dy, c))); cx += g[0].length + 1; } };
  const rect = (x, y, w, h, c) => { for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) put(x + i, y + j, c); };
  const hline = (x, y, w, c) => rect(x, y, w, 1, c), vline = (x, y, h, c) => rect(x, y, 1, h, c);
  // a sprite grid drawn with an automatic ink outline (and a moonlit rim on its upper-left edges at night)
  function sprite(rows, x0, y0, pal, { rim = null, rimChars = '' } = {}) {
    const at = (x, y) => (rows[y] || '')[x] || '.';
    const h = rows.length, w = rows[0].length;
    for (let y = -1; y <= h; y++) for (let x = -1; x <= w; x++) {
      const c = at(x, y);
      if (c !== '.') { put(x0 + x, y0 + y, pal[c]); continue; }
      const n = [[1, 0], [-1, 0], [0, 1], [0, -1]].find(([dx, dy]) => at(x + dx, y + dy) !== '.');
      if (n) put(x0 + x, y0 + y, rim && rimChars.includes(at(x + n[0], y + n[1])) && n[0] >= 0 ? rim : pal.O || C.ink);
    }
  }

  // ---------- the buildings on the street; services first ----------
  const BASE = 160;
  const SHOPS = [
    { x: 2, w: 60, kind: 'gate', name: 'hestia' },
    { x: 68, w: 76, kind: 'shop', name: 'ollama', wall: '#3d3f4c', wallS: '#33353f', trim: '#5a5d6b', roof: 'gable', floors: 2, awning: ['#4b5160', '#373c49'] },
    { x: 150, w: 44, kind: 'house', wall: '#45404a', wallS: '#3a3540', trim: '#5f5864', roof: 'flat', floors: 3 },
    { x: 200, w: 74, kind: 'shop', name: 'comfyui', wall: '#3a4049', wallS: '#30353d', trim: '#58606b', roof: 'mansard', floors: 2, awning: ['#55505c', '#403b46'] },
    { x: 308, w: 66, kind: 'shop', name: 'whisper', wall: '#433f45', wallS: '#38343a', trim: '#615b63', roof: 'gable', floors: 2, awning: ['#4a5258', '#363d43'] },
    { x: 380, w: 58, kind: 'shop', name: 'piper', wall: '#3b3d48', wallS: '#31333d', trim: '#575a68', roof: 'tower', floors: 3, awning: ['#544c50', '#3f383c'] },
  ];

  function sky() {
    for (let y = 0; y < GH; y++) hline(0, y, GW, C.sky[Math.min(3, Math.floor(y / 30))]);
    for (let i = 0; i < 90; i++) { const x = Math.floor(R() * GW), y = Math.floor(R() * 70); put(x, y, R() < .3 ? C.star : C.star2); }
    // moon with a lit rim
    const mx = 392, my = 26;
    for (let y = -9; y <= 9; y++) for (let x = -9; x <= 9; x++) { const d = Math.hypot(x, y); if (d <= 8.6) put(mx + x, my + y, d > 7.4 || (x - 2) ** 2 + (y + 2) ** 2 < 6 || (x + 3) ** 2 + (y - 3) ** 2 < 3 ? C.moonS : C.moon); }
    glow(mx, my, 40, .12, '200,210,255');
  }
  function skyline(top0, top1, color, hi, win, winP, seed, size, t = 0) {
    const r = rng(seed); let x = -4, n = 0;
    while (x < GW) {
      const w = 10 + Math.floor(r() * 22), top = top0 + Math.floor(r() * (top1 - top0)), kind = r();
      rect(x, top, w, BASE - top, color);
      hline(x, top, w, hi);
      if (kind < .2) { for (let i = 0; i < w / 2; i++) hline(x + i, top - i, w - i * 2, color); }                 // a pitched roof
      else if (kind < .3) { vline(x + (w >> 1), top - 12, 12, color); put(x + (w >> 1), top - 13, hi); }     // a spire
      else if (kind < .38) { for (let i = 0; i < 4; i++) hline(x + i + 2, top - 4 + i, w - 4 - i * 2, color); }  // a dome
      for (let wy = top + 4; wy < BASE - 6; wy += size + 3) for (let wx = x + 2; wx < x + w - size; wx += size + 3)
        { n++; if ((r() < winP) !== (hash(n + seed, Math.floor(t / 1700)) > .985)) rect(wx, wy, size, size, win); }
      x += w + (r() < .3 ? 2 : 0);
    }
  }
  // a window on a facade: frame, panes, sill; lit or not; shutters on houses
  function windowAt(x, y, w, h, lit, b, shutters) {
    rect(x - 1, y - 1, w + 2, h + 2, C.ink);
    rect(x, y, w, h, lit ? C.lit : C.glass);
    if (lit) { rect(x, y, w, 2, C.litH); vline(x + (w >> 1), y, h, C.litS); hline(x, y + (h >> 1), w, C.litS); glow(x + w / 2, y + h / 2, 12, .28); }
    else { vline(x + (w >> 1), y, h, C.ink); hline(x, y + (h >> 1), w, C.ink); put(x + 1, y + 1, '#2c3448'); }
    hline(x - 2, y + h + 1, w + 4, b.trim); hline(x - 2, y + h + 2, w + 4, C.ink);
    if (shutters) { rect(x - 4, y, 3, h, b.wallS); rect(x + w + 1, y, 3, h, b.wallS); vline(x - 4, y, h, C.ink); vline(x + w + 3, y, h, C.ink); }
  }
  function facade(b, state) {
    const ground = 56, upper = 32, top = BASE - ground - upper * (b.floors - 1);
    // walls: a lit left edge, plaster speckle, a cornice per floor
    rect(b.x, top, b.w, BASE - top, b.wall);
    vline(b.x + b.w - 1, top, BASE - top, b.wallS); vline(b.x + b.w - 2, top, BASE - top, b.wallS);
    const r = rng(b.x * 7 + 1);
    for (let i = 0; i < b.w * (BASE - top) / 40; i++) put(b.x + Math.floor(r() * b.w), top + Math.floor(r() * (BASE - top)), b.wallS);
    for (let f = 0; f < b.floors; f++) { const y = BASE - ground - upper * f; hline(b.x - 1, y, b.w + 2, b.trim); hline(b.x - 1, y + 1, b.w + 2, C.ink); }
    vline(b.x, top, BASE - top, C.ink); vline(b.x + b.w, top, BASE - top, C.ink);
    // roof
    if (b.roof === 'gable') {
      const peak = 26;
      for (let i = 0; i <= peak; i++) { const half = Math.round((b.w / 2 + 4) * i / peak); hline(b.x + b.w / 2 - half, top - peak + i, half * 2, i % 4 === 3 ? '#1b1d26' : '#262935'); }
      for (let i = 0; i <= peak; i++) { const half = Math.round((b.w / 2 + 4) * i / peak); put(b.x + b.w / 2 - half - 1, top - peak + i, C.rim); put(b.x + b.w / 2 + half, top - peak + i, C.ink); }
      rect(b.x + b.w - 20, top - 22, 7, 14, '#2f303a'); hline(b.x + b.w - 21, top - 23, 9, C.ink); vline(b.x + b.w - 21, top - 22, 14, C.rim);
      // a round attic window
      const ax = b.x + (b.w >> 1), ay = top - 10;
      for (let y = -3; y <= 3; y++) for (let x = -3; x <= 3; x++) if (x * x + y * y <= 10) put(ax + x, ay + y, x * x + y * y > 6 ? C.ink : state.attic ? C.lit : C.glass);
      if (state.attic) glow(ax, ay, 9, .3);
    } else if (b.roof === 'mansard') {
      for (let i = 0; i < 16; i++) hline(b.x - 3 + Math.round(i / 3), top - 16 + i, b.w + 6 - Math.round(i / 3) * 2, i % 4 === 3 ? '#1b1d26' : '#262935');
      hline(b.x - 3, top - 17, b.w + 6, C.rim);
      for (const dx of [12, b.w - 22]) windowAt(b.x + dx, top - 12, 8, 8, state.attic && dx === 12, b, false);
    } else if (b.roof === 'flat') {
      hline(b.x - 2, top - 3, b.w + 4, b.trim); rect(b.x - 2, top - 2, b.w + 4, 2, '#2b2d38'); hline(b.x - 2, top - 4, b.w + 4, C.rim);
      rect(b.x + 6, top - 14, 6, 11, '#2f303a'); hline(b.x + 5, top - 15, 8, C.ink); vline(b.x + 5, top - 14, 11, C.rim);
      // rooftop washing line and a plant
      for (let x = b.x + 16; x < b.x + b.w - 6; x++) put(x, top - 10 + Math.round(Math.sin((x - b.x - 16) / 8) * 1.5), '#5a5d6b');
      rect(b.x + 22, top - 9, 3, 5, '#9aa0b5'); rect(b.x + 30, top - 9, 4, 4, '#6f5a70');
    } else if (b.roof === 'tower') {
      for (let i = 0; i <= 30; i++) { const half = Math.round((b.w / 2 - 4) * i / 30); hline(b.x + b.w / 2 - half, top - 30 + i, half * 2, i % 4 === 3 ? '#1b1d26' : '#262935'); put(b.x + b.w / 2 - half - 1, top - 30 + i, C.rim); }
      vline(b.x + b.w / 2, top - 38, 8, '#5a5d6b'); put(b.x + b.w / 2, top - 39, C.lit);
      // a clock face under the eave
      const cx = b.x + b.w / 2, cy = top + 12;
      for (let y = -6; y <= 6; y++) for (let x = -6; x <= 6; x++) { const d = x * x + y * y; if (d <= 36) put(cx + x, cy + y, d > 25 ? C.ink : '#d9d4c3'); }
      vline(cx, cy - 4, 5, C.ink); hline(cx, cy, 3, C.ink); glow(cx, cy, 10, .15, '255,240,200');
    }
    // upper floors
    for (let f = 1; f < b.floors; f++) {
      const y = BASE - ground - upper * f + 8, n = Math.max(2, Math.floor((b.w - 8) / 22));
      for (let i = 0; i < n; i++) {
        const wx = b.x + Math.round((b.w - n * 12) / (n + 1)) * (i + 1) + i * 12;
        if (b.roof === 'tower' && f === b.floors - 1) continue;
        windowAt(wx, y, 10, 15, state.up[(f * 3 + i) % state.up.length], b, b.kind === 'house');
        if (b.kind === 'house' && i === 0 && f === 1) { rect(wx - 2, y + 18, 14, 3, '#3a2f2d'); put(wx, y + 17, '#c45a6a'); put(wx + 4, y + 16, '#e0a3b0'); put(wx + 8, y + 17, '#c45a6a'); put(wx + 2, y + 17, '#4e7a5a'); put(wx + 6, y + 17, '#4e7a5a'); }
      }
    }
    // ground floor: a door, a shop window, an awning, a hanging sign
    const dx = b.x + b.w - 26, dw = 16, dh = 44, dy = BASE - dh;
    for (let y = 0; y < dh; y++) for (let x = 0; x < dw; x++) {
      const arch = y < 4 && (x < 4 - y || x > dw - 5 + y); if (arch) continue;
      const edge = x === 0 || x === dw - 1 || (y < 5 && (x <= 4 - y + 1 || x >= dw - 6 + y));
      put(dx + x, dy + y, edge ? C.ink : state.open ? (y < dh - 1 ? (x > 6 ? C.lit : C.litS) : C.ink) : (x % 5 === 2 ? C.woodS : x < 3 ? C.woodH : C.wood));
    }
    if (!state.open) { put(dx + dw - 4, dy + 24, '#d9c48a'); hline(dx + 2, dy + 12, dw - 4, C.woodS); hline(dx + 2, dy + 28, dw - 4, C.woodS); }
    else glow(dx + dw / 2, dy + dh / 2, 22, .45);
    // door step
    hline(dx - 2, BASE - 1, dw + 4, '#4a4d5a');
    if (b.kind === 'shop') {
      const wx = b.x + 8, ww = b.w - 44, wy = BASE - 38, wh = 26;
      rect(wx - 2, wy - 2, ww + 4, wh + 6, b.trim); rect(wx - 1, wy - 1, ww + 2, wh + 2, C.ink);
      rect(wx, wy, ww, wh, state.awake ? '#3d3424' : state.half ? '#2c2a26' : C.glass);
      if (state.half) glow(wx + ww / 2, wy + wh / 2, 14, .15);
      if (state.awake) {
        rect(wx, wy + wh - 8, ww, 8, '#2a2420'); glow(wx + ww / 2, wy + wh / 2, 22, .4);
        // wares on display, warm-lit
        for (let i = 0; i < ww - 4; i += 6) { rect(wx + 2 + i, wy + wh - 12 - (i % 12 ? 2 : 5), 4, i % 12 ? 4 : 7, ['#e8a317', '#c8b27a', '#8cc4ff', '#ffd866'][i / 6 % 4]); }
        rect(wx, wy, ww, 3, '#ffd86655'.slice(0, 7));
      } else { for (let i = 2; i < ww - 2; i += 9) put(wx + i, wy + 2, '#2c3448'); }
      // awning: stripes, a scalloped edge
      const ax = wx - 4, aw = ww + 8, ay = wy - 12;
      for (let y = 0; y < 8; y++) for (let x = 0; x < aw - y; x++) put(ax + x + Math.floor(y / 2), ay + y, Math.floor((x + Math.floor(y / 2)) / 4) % 2 ? b.awning[0] : b.awning[1]);
      for (let x = 0; x < aw; x += 4) { put(ax + x + 4, ay + 8, b.awning[1]); put(ax + x + 5, ay + 8, b.awning[1]); }
      hline(ax, ay - 1, aw, C.ink);
    } else if (b.kind === 'house') {
      windowAt(b.x + 8, BASE - 36, 10, 15, state.up[0], b, true);
    }
    // the sign: a bracket off the wall over the door, a board with the service's name
    if (b.name && b.kind === 'shop') {
      const sx = dx - 6, sy = BASE - 60, tw = tw_(b.name) + 4;
      hline(sx - tw + 6, sy, tw + 4, C.ink); hline(sx - tw + 6, sy - 1, tw + 4, '#5a5d6b');
      vline(sx - tw + 8, sy + 1, 2, C.ink); vline(sx + 6, sy + 1, 2, C.ink);
      rect(sx - tw + 5, sy + 3, tw + 6, 9, C.ink); rect(sx - tw + 6, sy + 4, tw + 4, 7, state.awake ? '#e9dfc4' : '#8d8a80');
      text(b.name, sx - tw + 8, sy + 5, state.awake ? '#2b2520' : '#3b3a36');
      if (state.awake) glow(sx - tw / 2 + 6, sy + 8, 14, .2, '255,230,170');
    }
  }
  function gate(b) {
    // the gatehouse at the head of the street: a stone arch, two lanterns (glowing globes), the name over it
    const top = BASE - 96;
    rect(b.x, top, b.w, BASE - top, '#3b3e4a');
    for (let y = top + 2; y < BASE; y += 5) for (let x = b.x + ((y / 5) % 2 ? 0 : 4); x < b.x + b.w; x += 8) { hline(x, y, 7, '#343743'); put(x + 7, y, '#2a2c36'); }
    for (let y = top; y < BASE; y += 5) hline(b.x, y, b.w, '#2e313c');
    vline(b.x, top, BASE - top, C.ink); vline(b.x + b.w, top, BASE - top, C.ink); vline(b.x + 1, top, BASE - top, '#4a4e5c');
    // crenellations, rim lit
    for (let x = b.x - 2; x < b.x + b.w + 2; x += 8) { rect(x, top - 6, 5, 6, '#3b3e4a'); hline(x, top - 7, 5, C.rim); vline(x - 1, top - 6, 6, C.ink); }
    hline(b.x - 2, top - 1, b.w + 4, C.ink);
    // the arch: deep, the far street seen through it
    const ax = b.x + 14, aw = b.w - 28, ay = BASE - 58;
    for (let y = 0; y < 58; y++) for (let x = 0; x < aw; x++) {
      const cx = x - aw / 2 + .5, r = aw / 2;
      if (y < r && cx * cx + (y - r) ** 2 > r * r) continue;
      const edgeD = y < r ? r - Math.sqrt(cx * cx + (y - r) ** 2) : Math.min(x, aw - 1 - x);
      put(ax + x, ay + y, edgeD < 1 ? C.ink : edgeD < 3 ? '#4a4e5c' : y > 50 ? '#20222b' : '#16181f');
    }
    text(b.name, b.x + b.w / 2 - 12, top + 10, '#c9ccd6');
    hline(b.x + b.w / 2 - 15, top + 8, 30, C.ink); hline(b.x + b.w / 2 - 15, top + 16, 30, C.ink);
    for (const lx of [b.x + 6, b.x + b.w - 7]) { vline(lx, BASE - 62, 6, C.ink); rect(lx - 2, BASE - 68, 5, 5, C.litH); rect(lx - 1, BASE - 67, 3, 3, '#ffffff'); glow(lx, BASE - 66, 16, .45); }
  }

  // a side street running back between two shops: walls converging on a far lit corner
  function sideStreet(x0, x1) {
    const vx = (x0 + x1) / 2, vy = 128, top = 60;
    rect(x0, top, x1 - x0, BASE - top, '#121420');
    for (let y = top; y < BASE; y++) {
      const k = (y - top) / (BASE - top);
      const l = Math.round(x0 + (vx - 7 - x0) * (1 - k) * .0 + 0), r = x1;
      // side walls: the near edge at the facades, the far edge closing in towards the vanishing point
      const wl = Math.round(x0 + (vx - 8 - x0) * .5 * (1 - Math.abs(y - vy) / (BASE - top)));
      const wr = Math.round(x1 - (x1 - vx - 8) * .5 * (1 - Math.abs(y - vy) / (BASE - top)));
      for (let x = x0; x <= wl; x++) put(x, y, (x + y) % 9 === 0 ? '#22253280' .slice(0, 7) : '#1b1d28');
      for (let x = wr; x < x1; x++) put(x, y, (x - y) % 9 === 0 ? '#262938' : '#20232f');
      void l; void r;
    }
    // the far end: a house front with one warm window and a lamp
    rect(vx - 7, 108, 14, 34, '#2a2c38'); rect(vx - 3, 116, 5, 6, C.lit); glow(vx, 119, 10, .35);
    for (let y = 142; y < BASE; y++) { const k = (y - 142) / (BASE - 142), half = 7 + k * ((x1 - x0) / 2 - 7); hline(Math.round(vx - half), y, Math.round(half * 2), y % 3 ? C.cob : C.cobH); }
    vline(x0 + 4, 120, 40, C.iron); rect(x0 + 2, 116, 5, 4, C.litH); glow(x0 + 4, 118, 14, .4);
    vline(x0, 60, BASE - 60, C.ink); vline(x1, 60, BASE - 60, C.ink);
  }
  function spill(x, w) {
    for (let y = BASE; y < 168; y++) { const k = (y - BASE) / 8; for (let i = -Math.round(k * 4); i < w + Math.round(k * 4); i++) put(x + i, y, '#4a4232', .55 - k * .4); }
  }
  // festoon lights strung across the street: a sagging wire, bulbs alternating warm and white
  function stringLights(pts, seed, t = 0) {
    for (let s_ = 0; s_ < pts.length - 1; s_++) {
      const [x0, y0] = pts[s_], [x1, y1] = pts[s_ + 1], n = x1 - x0;
      for (let i = 0; i <= n; i++) {
        const u = i / n, y = Math.round(y0 + (y1 - y0) * u + Math.sin(u * Math.PI) * 10);
        put(x0 + i, y, '#0b0c10');
        if (i % 9 === 4) { const warm = (i / 9 + seed) % 3 !== 0; if (hash(i + seed * 50, Math.floor(t / 350)) > .93) { put(x0 + i, y + 1, '#6b5523'); continue; } put(x0 + i, y + 1, warm ? C.lit : '#ffffff'); put(x0 + i, y + 2, warm ? C.litS : C.litH); glow(x0 + i, y + 2, 6, .35, warm ? '255,200,90' : '230,235,255'); }
      }
    }
  }
  function street() {
    // far sidewalk: pavers
    for (let y = BASE; y < 168; y++) for (let x = 0; x < GW; x++) put(x, y, (x + (y > 163 ? 6 : 0)) % 12 === 0 || y === 164 ? C.walkJ : C.walk);
    hline(0, 168, GW, C.curb); hline(0, 169, GW, C.ink);
    // road: cobbles in staggered rows, each lit on top
    for (let row = 0; row < 6; row++) {
      const y = 170 + row * 3;
      for (let x = -(row % 2) * 3; x < GW; x += 6) { hline(x, y, 5, C.cobH); hline(x, y + 1, 5, C.cob); put(x + 5, y, C.cobJ); put(x + 5, y + 1, C.cobJ); hline(x, y + 2, 6, C.cobJ); }
    }
    // near sidewalk
    for (let y = 188; y < GH; y++) for (let x = 0; x < GW; x++) put(x, y, x % 14 === 0 ? C.walkJ : '#25272f');
    hline(0, 188, GW, C.curb);
  }
  function lamp(x, front, t = 0) {
    // an iron post with a glowing globe; front lamps stand on the near sidewalk and pass in front of everything
    const foot = front ? GH : 167, top = foot - (front ? 106 : 70);
    vline(x, top + 6, foot - top - 6, C.iron); vline(x + 1, top + 6, foot - top - 6, C.ironH);
    rect(x - 2, foot - 4, 6, 4, C.iron); hline(x - 3, top + 5, 8, C.iron);
    for (let y = -4; y <= 4; y++) for (let xx = -4; xx <= 4; xx++) { const d = xx * xx + y * y; if (d <= 18) put(x + xx, top + y, d > 12 ? C.iron : d > 5 ? C.litH : '#ffffff'); }
    glow(x, top, front ? 34 : 26, .55); glow(x, foot - 2, front ? 30 : 22, .22);
    for (let m = 0; m < 3; m++) { const a = t / (300 + m * 90) + m * 2.1 + x; put(x + Math.cos(a) * (6 + m * 2), top + Math.sin(a * 1.7) * (4 + m), '#d9d4c3'); }
    // its pool of light on the paving
    const py = front ? 192 : 165;
    for (let y = -3; y <= 3; y++) for (let xx = -24; xx <= 24; xx++) if ((xx / 24) ** 2 + (y / 3) ** 2 < 1) put(x + xx, py + y, '#3a3830', 1 - Math.hypot(xx / 24, y / 3));
  }
  function railing() {
    hline(0, 186, GW, C.iron); hline(0, 187, GW, C.ironH);
    for (let x = 2; x < GW; x += 9) { vline(x, 186, 14, C.iron); put(x, 185, C.ironH); }
  }
  // townsfolk: small cloaked figures with lanterns or baskets, in muted colours; a cat
  // Townsfolk, at her height (about 42 px from hat to heel): coats, a long dress, a child. A 4-frame walk tied to
  // the distance covered so feet don't slide; facing right, flipped for left.
  // Townsfolk in her proportions (a big RPG head, about 2.7 heads tall, 43 px), so nobody looks a size apart.
  // Coats, a long dress, a child; a 4-frame walk tied to the distance covered. Facing right; flipped for left.
  const FOLK_HEAD = [
    '....hhhhhh......',
    '..hhhhhhhhhh....',
    '.hhhhhhhhhhhh...',
    '.hhhhhhhhhhhhh..',
    'hhhhhhhhhhhhhh..',
    'hhhhhhhhhhffhh..',
    'hhhhhhfffffffh..',
    'hhhhhfffffffff..',
    'hhhhhffffffeff..',
    'hhhhhffffffeff..',
    '.hhhhfffffffff..',
    '.hhhhffffffffF..',
    '..hhhfffffffF...',
    '....hFFFFFFF....',
  ];
  function folkRows({ kind = 'coat', hat = false, step = null }) {
    const child = kind === 'child', tall = child ? 34 : 43, Wd = 16;
    const rows = Array.from({ length: tall }, () => Array(Wd).fill('.'));
    const P_ = (x, y, c) => { if (rows[y] && x >= 0 && x < Wd) rows[y][x] = c; };
    const bob = step !== null && step % 2 === 1 ? 1 : 0;
    FOLK_HEAD.forEach((r, y) => [...r].forEach((c, x) => c !== '.' && P_(x, y + bob, c)));
    P_(11, 12 + bob, 'm');
    if (hat) { for (let x = 0; x <= 15; x++) P_(x, 3 + bob, 'k'); for (let y = 0; y < 3; y++) for (let x = 3; x <= 11; x++) P_(x, y + bob, 'k'); for (let x = 3; x <= 11; x++) P_(x, 2 + bob, 'K'); }
    const neck = 14, torsoEnd = child ? 22 : 27, hemEnd = kind === 'dress' ? 38 : child ? 25 : 32;
    P_(7, neck + bob, 'F'); P_(8, neck + bob, 'F');
    for (let y = neck + 1; y <= hemEnd; y++) {
      const flare = y > torsoEnd ? Math.min(2, Math.round((y - torsoEnd) / (kind === 'dress' ? 4 : 2))) : 0;
      const sh = y === neck + 1 ? 1 : 0, x0 = 4 - flare + sh, x1 = 11 + flare - sh;
      for (let x = x0; x <= x1; x++) P_(x, y + bob, x >= x1 - 1 ? 'C' : (kind !== 'dress' && x === 8 && y > neck + 2 && y < torsoEnd) ? 'C' : 'c');
    }
    if (kind !== 'dress') for (let x = 4; x <= 11; x++) P_(x, (child ? 20 : 23) + bob, 'b');   // a belt
    P_(12, (child ? 21 : 24) + bob, 'f'); P_(12, (child ? 22 : 25) + bob, 'F');                 // a hand
    const legTop = hemEnd + 1 + bob, foot = tall - 1, sw = step === null ? [0, 0] : [[2, -2], [0, 0], [-2, 2], [0, 0]][step % 4];
    for (const [k, lx] of [[0, 6], [1, 9]]) {
      for (let y = legTop; y < foot; y++) { const u = (y - legTop) / Math.max(1, foot - legTop); const x = Math.round(lx + sw[k] * u); P_(x, y, 'l'); P_(x + 1, y, k ? 'L' : 'l'); }
      const fx = Math.round(lx + sw[k]); P_(fx, foot, 'B'); P_(fx + 1, foot, 'B'); P_(fx + 2, foot, 'B');
    }
    return rows.map(r => r.join(''));
  }
  function person(x, foot, { coat, hat = null, face = '#d9b8a0', hair = '#2a2224', lantern = false, flip = 1, step = null, kind = 'coat' }) {
    let rows = folkRows({ kind, hat: !!hat, step });
    if (flip < 0) rows = rows.map(r => [...r].reverse().join(''));
    const pal = { h: hair, f: face, F: '#b8957f', e: '#1a1a1a', m: '#a8645c', c: coat, C: shade(coat), b: shade(shade(coat)), l: '#2a2b33', L: '#1f2027', B: '#121317', k: hat || '#000', K: '#3a3a46', O: C.ink };
    sprite(rows, x, foot - rows.length + 1, pal, { rim: C.rim, rimChars: 'hcCk' });
    if (lantern) { const lx = x + (flip > 0 ? 14 : 1), ly = foot - 16; vline(lx, ly - 3, 3, C.ink); rect(lx - 1, ly, 3, 4, C.litH); glow(lx, ly + 2, 12, .4); }
  }
  const shade = hex => '#' + [1, 3, 5].map(i => Math.round(parseInt(hex.slice(i, i + 2), 16) * .72).toString(16).padStart(2, '0')).join('');
  function cat(x, y, t = 0) {
    const tail = [[[9, 3], [10, 2], [11, 1], [11, 0]], [[9, 3], [10, 3], [11, 2], [12, 1]], [[9, 3], [10, 2], [10, 1], [10, 0]]][Math.floor(t / 400) % 4 === 3 ? 1 : Math.floor(t / 1300) % 2 ? 2 : 0];
    tail.forEach(([dx, dy]) => put(x + dx + 1, y + dy - 1, '#101116'));
    sprite(['k.......k.', 'kk.....kk.', 'kkk...kkk.', '.kkkkkkkkk', '..kkkkkkk.', '..k.k.k.k.'], x, y, { k: '#101116', O: '#2a2d3a' });
    if (Math.floor(t / 3100) % 5 !== 4 || t % 3100 > 160) { put(x + 1, y + 2, C.lit); put(x + 8, y + 2, C.lit); }
  }
  function her(x, foot, opts) {
    const rows = Walker.build(opts.view || 'q3', opts), y0 = foot - Walker.FOOT - 1;
    sprite(rows, x, y0, Hestia.PAL, { rim: C.rim, rimChars: 'jhH' });
    // what she carries sits in her near hand, gripped: the letter over her fingers
    if (opts.carry && rows.hand) letter(x + rows.hand[0] - 2, y0 + rows.hand[1] - 2);
  }

  // ---------- the story, one loop ----------
  // A request flies in to the gate; Hestia catches it, walks it down the street to comfyui and knocks. comfyui wakes:
  // its door glows while it starts, then the shop lights up and she turns to us. Meanwhile ollama, left idle, dozes off.
  const FR = 70, STRIDE = 13.2 / 8;                      // ms per frame; px she covers per frame (her walk's stride)
  const GATE_X = 10, DOOR_X = 234, T_WALK = 1300, T_ARRIVE = T_WALK + Math.round((DOOR_X - GATE_X) / STRIDE) * FR;
  const T_KNOCK = T_ARRIVE + 280, T_WAKE = T_KNOCK + 1200, T_UP = T_WAKE + 1500, P = T_UP + 2600;
  const T_OLLAMA = 7600;
  const FOLK = [
    { x0: 470, v: -1.9, foot: 166, o: { coat: '#4e5466', hat: '#2b2a33', lantern: true } },
    { x0: 300, v: 1.6, foot: 166, o: { coat: '#5a4d55', hair: '#6b4a3a', kind: 'dress' } },
    { x0: 150, v: 1.6, foot: 166, o: { coat: '#3f5257', hair: '#c9a96a', kind: 'child' } },
    { x0: 40, v: 2, foot: 196, o: { coat: '#4a4f5e', hat: '#1f2027' } },
    { x0: 420, v: -1.8, foot: 196, o: { coat: '#55505e', hair: '#1c1c22', kind: 'dress', lantern: true } },
  ];
  const plane = t => {                                   // the request: a paper plane gliding in to her hand
    const u = clamp(t / 1000); if (u >= 1) return;
    const x = -14 + (GATE_X + 12 + 14) * inOut(u), y = 100 + 34 * u - Math.sin(u * Math.PI) * 18;
    sprite(['OOO......', '.OwwOO...', '..OwwwwOO', '.OssOO...', 'OOO......'].map(r => r.replace(/O/g, '.')), Math.round(x - 4), Math.round(y - 2), { w: '#ecedf0', s: '#aeb0ba', O: C.ink });
    for (let k = 1; k < 6; k++) { const u2 = clamp(u - k * .05); put(-14 + (GATE_X + 26) * inOut(u2) - 4, 100 + 34 * u2 - Math.sin(u2 * Math.PI) * 18, '#666a79', 1 - k / 6); }
  };
  const letter = (x, y) => sprite(['wwwww', 'wWwWw', 'wwWww'], x, y, { w: '#ecedf0', W: '#aeb0ba', O: C.ink });
  window.P = P;
  window.render = t => {
    t = ((t % P) + P) % P; clearFx();
    const frame = Math.floor(t / FR);
    sky();
    // stars twinkle
    for (let i = 0; i < 12; i++) if (hash(i, Math.floor(t / 500)) > .7) put(Math.floor(hash(i, 1) * GW), Math.floor(hash(i, 2) * 60), '#ffffff');
    skyline(22, 64, C.far, C.farHi, C.farWin, .06, 7, 1, t);
    for (let y = 70; y < 112; y++) for (let x = 0; x < GW; x++) put(x, y, '#1e2130', (y - 70) / 60);
    skyline(46, 86, C.midC, C.midHi, C.midWin, .14, 19, 2, t + 800);
    for (let y = 92; y < 120; y++) for (let x = 0; x < GW; x++) put(x, y, '#232636', (y - 92) / 70);
    // service states over the loop
    const ollamaLv = t < T_OLLAMA ? 1 : t < T_OLLAMA + 700 ? .5 : 0;
    const states = {
      ollama: { awake: ollamaLv >= 1, half: ollamaLv === .5, open: false, up: [ollamaLv > 0, false, ollamaLv >= 1], attic: ollamaLv >= 1 },
      comfyui: { awake: t >= T_UP, open: t >= T_WAKE && t < T_UP, up: [t >= T_UP + 300, false, t >= T_UP + 600], attic: t >= T_UP + 900 },
      whisper: { awake: true, open: false, up: [false, true, false], attic: false },
      piper: { awake: false, open: false, up: [false, true, false] },
      house: { up: [true, t > 5200, true, true, false, false] },
    };
    for (const b of SHOPS) b.kind === 'gate' ? gate(b) : facade(b, states[b.name || 'house']);
    for (let i = 1; i < SHOPS.length; i++) { const x0 = SHOPS[i - 1].x + SHOPS[i - 1].w + 1, x1 = SHOPS[i].x; if (x1 - x0 < 20) rect(x0, 100, x1 - x0, BASE - 100, '#101118'); }
    sideStreet(275, 307);
    street();
    for (const b of SHOPS) { const st = states[b.name]; if (!st || b.kind !== 'shop') continue;
      if (st.awake) spill(b.x + 8, b.w - 44); if (st.open) spill(b.x + b.w - 26, 16); }
    // z's off sleeping shops' roofs
    for (const [name, x, y] of [['ollama', 132, 50], ['piper', 418, 34], ['comfyui', 262, 54]]) {
      const st = states[name]; if (st.awake || st.half || st.open) continue;
      const u = ((t + x * 13) % 2400) / 2400; zee(u < .45 ? 's' : 'm', x + u * 4 + Math.sin(u * 5), y - u * 14, u < .6 ? 'z' : 'q');
    }
    // the house chimney smokes a little
    for (let k = 0; k < 4; k++) { const u = ((t / 2600) + k / 4) % 1; const x = 159 + Math.sin(u * 5 + k) * 2 + u * 5, y = 40 - u * 24; for (let d = 0; d < 2 + u * 3; d++) put(x + d - 1, y, '#3a3d48', .8 - u); }
    stringLights([[96, 84], [176, 96], [262, 84]], 0, t); stringLights([[262, 84], [340, 96], [404, 86]], 1, t);
    lamp(120, false, t); lamp(296, false, t);
    cat(158, 101, t);
    // everyone on the far pavement, sorted by depth; Hestia among them
    const actors = [];
    for (const f of FOLK) {
      const span = GW + 60, d = f.v * frame;
      const x = ((f.x0 + d) % span + span) % span - 30;
      actors.push({ foot: f.foot, draw: () => person(Math.round(x), f.foot, { ...f.o, flip: Math.sign(f.v), step: Math.floor(Math.abs(d) / 2) % 4 }) });
    }
    actors.push({ foot: 167, draw: () => drawHer(t, frame) });
    actors.sort((a, b) => a.foot - b.foot).filter(a => a.foot < 180).forEach(a => a.draw());
    plane(t);
    railing(); lamp(60, true, t); lamp(410, true, t);
    actors.filter(a => a.foot >= 180).forEach(a => a.draw());
    flushFx();
  };
  function drawHer(t, frame) {
    const top = y => 167 - Walker.FOOT - 1 + y;
    if (t < T_WALK) {                                     // at the gate: catches the request, looks at us
      const caught = t > 1000;
      her(GATE_X, 167, { view: 'q3', head: caught ? null : 'front', face: caught ? 'open' : t % 1600 > 1450 ? 'blink' : 'up', carry: caught });
    } else if (t < T_ARRIVE) {                            // walks it down the street
      const f = Math.floor((t - T_WALK) / FR), x = Math.round(GATE_X + f * STRIDE);
      her(x, 167, { view: 'q3', step: f % 8, face: f % 40 === 39 ? 'blink' : 'open', carry: true });
    } else if (t < T_WAKE) {                               // turns to the door and knocks twice
      const kt = t - T_KNOCK, k = kt > 0 && kt < 900 ? [1, 0, 1, 0, 0, 0][Math.floor(kt / 150)] || 0 : 0;
      her(DOOR_X, 167, { view: 'back', pose: t < T_KNOCK ? null : 'knock', k });
      if (k) [[0, -2], [2, 0], [0, 2]].forEach(([dx, dy]) => { put(DOOR_X + 38 + dx * 1.5, top(23) + dy * 1.5, '#9aa0b5'); put(DOOR_X + 38 + dx * 2.2, top(23) + dy * 2.2, '#9aa0b5'); });
    } else if (t < T_UP) {                                 // the door glows while comfyui starts; she waits, the letter handed in
      her(DOOR_X, 167, { view: 'back' });
    } else {                                               // it's up: she turns round to us, pleased
      her(DOOR_X, 167, { view: 'q3', head: 'front', face: t - T_UP > 1800 && t - T_UP < 1950 ? 'blink' : 'smile' });
    }
  }
}
