// The README hero, take two: a top-down (oblique, JRPG) town square at night. The services are shops round the
// square; Hestia carries each request from shop to shop. Back row of shop fronts, the square with a fountain, stalls
// and a crowd, a cross street running off the top, and the roofs of the near row along the bottom (folk pass behind).
// Uses effects.html's buffer (put, glow, flushFx) and walker.js for her. Sized for GitHub's README column (838 px):
// 416 x 240 sprite px at S = 2 is 832 x 480, so the browser never resamples it.
function town() {
  S = 2;
  const GW = 416, GH = 240, W = GW * S, Hh = GH * S;
  Object.assign(stage.style, { width: W + 'px', height: Hh + 'px' });
  makeFx(W, Hh);
  const C = {
    ink: '#0b0c10', rim: '#566aa8', lit: '#ffd866', litH: '#fff1b8', litS: '#e8a317', glass: '#1a2030', glassH: '#2c3448',
    cob: '#2a2c36', cobH: '#333643', cobJ: '#1f2129', flag: '#30323d', flagJ: '#262832', curb: '#3d404c',
    iron: '#0e0f14', ironH: '#2a2d3a', wood: '#4a3b38', woodS: '#362b29', woodH: '#5e4b46', beam: '#2b2322',
    water: '#1d3440', waterH: '#3f6a78', waterL: '#8fb8c4', stone: '#4a4c57', stoneS: '#383a44', stoneH: '#5d606c',
  };
  const shade = (hex, k = .72) => '#' + [1, 3, 5].map(i => Math.round(parseInt(hex.slice(i, i + 2), 16) * k).toString(16).padStart(2, '0')).join('');
  const rect = (x, y, w, h, c, a) => { for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) put(x + i, y + j, c, a); };
  const hline = (x, y, w, c, a) => rect(x, y, w, 1, c, a), vline = (x, y, h, c, a) => rect(x, y, 1, h, c, a);
  const ellipse = (cx, cy, rx, ry, f) => { for (let y = -ry; y <= ry; y++) for (let x = -rx; x <= rx; x++) { const d = (x / rx) ** 2 + (y / ry) ** 2; if (d <= 1) f(cx + x, cy + y, d, x, y); } };
  // 3x5 font for the shop boards
  const FONT = {
    a: ['...', '.##', '#.#', '#.#', '.##'], c: ['...', '.##', '#..', '#..', '.##'], e: ['...', '.#.', '###', '#..', '.##'], f: ['.##', '#..', '##.', '#..', '#..'],
    h: ['#..', '#..', '##.', '#.#', '#.#'], n: ['...', '##.', '#.#', '#.#', '#.#'], i: ['.#.', '...', '.#.', '.#.', '.#.'], l: ['#..', '#..', '#..', '#..', '.#.'], m: ['.....', '####.', '#.#.#', '#.#.#', '#.#.#'],
    o: ['...', '.#.', '#.#', '#.#', '.#.'], p: ['...', '##.', '#.#', '##.', '#..'], r: ['...', '#.#', '##.', '#..', '#..'], s: ['...', '.##', '##.', '..#', '##.'],
    t: ['.#.', '###', '.#.', '.#.', '.##'], u: ['...', '#.#', '#.#', '#.#', '.##'], w: ['.....', '#...#', '#.#.#', '#.#.#', '.#.#.'], y: ['...', '#.#', '#.#', '.##', '##.'],
  };
  const textW = str => [...str].reduce((a, ch) => a + (FONT[ch] || FONT.o)[0].length + 1, -1);
  const text = (str, x, y, c) => { let cx = x; for (const ch of str) { const g = FONT[ch] || FONT.o; g.forEach((r, dy) => [...r].forEach((p, dx) => p === '#' && put(cx + dx, y + dy, c))); cx += g[0].length + 1; } };
  // a sprite grid with an automatic ink outline and a moonlit rim on its upper-left edges
  function sprite(rows, x0, y0, pal, { rim = null, rimChars = '' } = {}) {
    const at = (x, y) => (rows[y] || '')[x] || '.';
    const h = rows.length, w = rows[0].length;
    for (let y = -1; y <= h; y++) for (let x = -1; x <= w; x++) {
      const c = at(x, y);
      if (c !== '.') { if (pal[c]) put(x0 + x, y0 + y, pal[c]); continue; }
      const n = [[1, 0], [0, 1], [-1, 0], [0, -1]].find(([dx, dy]) => at(x + dx, y + dy) !== '.');
      if (n) put(x0 + x, y0 + y, rim && rimChars.includes(at(x + n[0], y + n[1])) && (n[0] > 0 || n[1] > 0) ? rim : pal.O || C.ink);
    }
  }

  // ======================= the town =======================
  const G = 116;                                  // the ground line of the back row (the foot of its walls)
  const BACK = [
    { name: 'hestia', x: -8, w: 78, h: 70, d: 30, roof: 'tower', kind: 'hall' },
    { name: 'ollama', x: 76, w: 74, h: 58, d: 28, roof: 'gable', wall: '#4d4642', roofC: ['#5a3a34', '#43292a'], door: 54, awn: ['#6b3036', '#a89c86'] },
    { x: 154, w: 44, h: 72, d: 24, roof: 'ridge', wall: '#3f4648', roofC: ['#2f3446', '#252836'], door: 14, kind: 'house' },
    { name: 'comfyui', x: 238, w: 76, h: 58, d: 28, roof: 'ridge', wall: '#47444f', roofC: ['#2f4642', '#243531'], door: 8, awn: ['#2f5a4a', '#a89c86'], dormers: true },
    { name: 'whisper', x: 320, w: 60, h: 62, d: 26, roof: 'gable', wall: '#4a4a44', roofC: ['#3b3446', '#2c2735'], door: 38, awn: ['#5a4a2e', '#a89c86'] },
    { name: 'piper', x: 386, w: 60, h: 66, d: 30, roof: 'ridge', wall: '#44404c', roofC: ['#4a2f30', '#382324'], door: 8 },
  ];
  const by = n => BACK.find(b => b.name === n);
  { const h = by('hestia'); h.window = [h.x + h.w - 34 + 15, G - h.h - h.d + 8]; }   // the tower window requests fly out of
  const doorX = b => b.x + b.door + 8;            // the middle of a shop's door
  const ST = { x0: 200, x1: 236 };                 // the cross street running north between the house and comfyui
  const NEAR = [{ x: -6, w: 158, top: 206, c: ['#3a2f34', '#2c2328'] }, { x: 268, w: 156, top: 208, c: ['#2f3442', '#242836'] }];

  function sky(t) {
    rect(0, 0, GW, 30, '#0f1018');
    const R = rng(31); for (let i = 0; i < 40; i++) { const x = Math.floor(R() * GW), y = Math.floor(R() * 22); put(x, y, hash(i, Math.floor(Fn / 8)) > .9 ? '#ffffff' : R() < .3 ? '#c9ccd6' : '#5d6170'); }
  }
  // the rooftops of the town beyond: silhouettes, a few lit attic windows, a bell tower
  function beyond() {
    const R = rng(77); let x = -6;
    while (x < GW) {
      const w = 18 + Math.floor(R() * 26), top = 6 + Math.floor(R() * 16), c = R() < .5 ? '#1a1c26' : '#1d2029';
      for (let y = top; y < 60; y++) { const ins = Math.max(0, 6 - (y - top)); hline(x + ins, y, w - ins * 2, (y - top) % 4 === 3 ? shade(c, .8) : c); }
      for (let i = 0; i < 6 - 0; i++) put(x + 6 - i, top + i, C.rim, .5);
      if (R() < .4) { const cx = x + 4 + Math.floor(R() * (w - 10)); rect(cx, top - 5, 4, 7, '#22242e'); hline(cx - 1, top - 6, 6, C.ink); }
      if (R() < .35) { rect(x + (w >> 1) - 1, top + 6, 3, 3, '#7a6128'); glow(x + (w >> 1), top + 7, 6, .25); }
      x += w + 1;
    }
    // a bell tower over everything, towards the right
    const tx = 344; rect(tx, 0, 18, 34, '#1b1d27'); vline(tx, 0, 34, C.rim, .6);
    for (let i = 0; i < 9; i++) hline(tx - 1 + i, -1 + i, 20 - i * 2, '#16171f');
    rect(tx + 6, 10, 6, 8, '#0b0c10'); rect(tx + 7, 12, 4, 6, '#4f4430');
  }
  // the cross street: cobbles running north to a far house front with one warm window
  function crossStreet() {
    const { x0, x1 } = ST;
    for (let y = 40; y < G; y++) for (let x = x0; x < x1; x++) put(x, y, (x + (y >> 2) * 3) % 6 === 0 || y % 4 === 0 ? C.cobJ : y % 4 === 1 ? C.cobH : C.cob);
    for (let y = 40; y < G; y++) for (let x = x1 - 7; x < x1; x++) put(x, y, '#15161d', .5);   // the shade of the shop on its right
    rect(x0 - 4, 14, x1 - x0 + 8, 26, '#3a3540'); for (let i = 0; i < 12; i++) hline(x0 - 6 + i, 2 + i, x1 - x0 + 12 - i * 2 + 2, i % 4 === 3 ? '#20222c' : '#272a35');
    rect(x0 + 6, 20, 8, 9, C.ink); rect(x0 + 7, 21, 6, 7, C.lit); hline(x0 + 7, 21, 6, C.litH); glow(x0 + 10, 25, 12, .4);
    rect(x1 - 14, 24, 8, 16, C.woodS); vline(x1 - 14, 24, 16, C.ink); vline(x1 - 7, 24, 16, C.ink); hline(x0 - 4, 39, x1 - x0 + 8, C.ink);
  }

  // ---- a shop or house of the back row: roof (seen from above), wall, windows, a door, an awning, a board ----
  function roof(b) {
    const top = G - b.h - b.d, eave = G - b.h, x0 = b.x - 3, x1 = b.x + b.w + 3, [lit, dark] = b.roofC || ['#2f3446', '#252836'];
    if (b.roof === 'ridge') {                 // ridge along the street: the back slope (thin, dark), the ridge, the front slope
      const ridge = top + Math.round(b.d * .35);
      for (let y = top; y < eave; y++) {
        const back = y < ridge, row = back ? 0 : (y - ridge) % 5;
        for (let x = x0; x < x1; x++) put(x, y, back ? shade(dark, .85) : row === 4 ? shade(lit, .7) : ((x + (Math.floor((y - ridge) / 5) % 2) * 3) % 7 === 0 ? shade(lit, .82) : lit));
      }
      hline(x0, ridge, x1 - x0, C.rim); hline(x0, top - 1, x1 - x0, C.ink); vline(x0 - 1, top, b.d, C.ink); vline(x1, top, b.d, C.ink);
      if (b.dormers) for (const dx of [14, b.w - 26]) {                       // little dormer windows in the front slope
        const wx = b.x + dx, wy = ridge + 4;
        rect(wx - 1, wy - 3, 14, 3, shade(dark, .9)); for (let i = 0; i < 4; i++) hline(wx - 1 + i, wy - 3 - i, 14 - i * 2, dark);
        rect(wx, wy, 12, b.d - (wy - top) - 4, b.wall); vline(wx, wy, b.d - (wy - top) - 4, C.ink); vline(wx + 11, wy, b.d - (wy - top) - 4, C.ink);
        b.attics = (b.attics || []); b.attics.push([wx + 3, wy + 2]);
      }
      // a chimney (cold: no smoke, no fire)
      rect(b.x + b.w - 18, top - 6, 7, 10, '#3a3540'); hline(b.x + b.w - 19, top - 7, 9, C.ink); vline(b.x + b.w - 19, top - 6, 10, C.rim);
    } else if (b.roof === 'gable') {         // the gable end faces the square: two slopes going back, a triangle of wall
      const mid = b.x + b.w / 2;
      for (let y = top; y < eave; y++) for (let x = x0; x < x1; x++) {
        const left = x < mid, row = (y - top) % 5 === 4;
        put(x, y, left ? (row ? shade(lit, .75) : lit) : (row ? shade(dark, .75) : dark));
      }
      vline(Math.floor(mid), top, b.d, C.rim); hline(x0, top - 1, x1 - x0, C.ink); vline(x0 - 1, top, b.d, C.ink); vline(x1, top, b.d, C.ink);
      const tri = b.d - 4;
      for (let i = 0; i < tri; i++) { const half = Math.round((b.w / 2) * (i + 1) / tri); hline(Math.round(mid - half), eave - tri + i, half * 2, i % 6 === 5 ? shade(b.wall, .9) : b.wall);
        put(Math.round(mid - half) - 1, eave - tri + i, C.woodH); put(Math.round(mid - half) - 2, eave - tri + i, C.ink); put(Math.round(mid + half), eave - tri + i, C.woodS); put(Math.round(mid + half) + 1, eave - tri + i, C.ink); }
      b.attics = [[Math.round(mid) - 3, eave - Math.round(tri * .55)]];
    } else if (b.roof === 'tower') {         // the hall: a stone tower with a pyramid roof and a long hall roof beside it
      for (let y = top + 8; y < eave; y++) for (let x = x0; x < x1; x++) put(x, y, (y - top) % 5 === 4 ? '#22252f' : x < b.x + b.w / 2 ? '#2c3040' : '#252836');
      hline(x0, top + 7, x1 - x0, C.ink);
      const tx = b.x + b.w - 34, tw = 30, th = 22;
      rect(tx, top - 6, tw, th + 8, '#3f4250'); vline(tx, top - 6, th + 8, C.ink); vline(tx + tw, top - 6, th + 8, C.ink); vline(tx + 1, top - 6, th + 8, '#55596a');
      for (let i = 0; i < 16; i++) { const half = Math.round(tw / 2 + 2 - i); if (half < 1) break; hline(tx + tw / 2 - half, top - 7 - i, half, '#2f3344'); hline(tx + tw / 2, top - 7 - i, half, '#232633'); put(tx + tw / 2 - half - 1, top - 7 - i, C.rim); }
      vline(tx + tw / 2, top - 26, 4, '#6b6e7a');
      // the tower window where requests come in and fly out
      rect(tx + 10, top + 2, 10, 12, C.ink); rect(tx + 11, top + 3, 8, 11, '#5a4a2a'); rect(tx + 12, top + 4, 6, 9, C.lit); glow(tx + 15, top + 8, 16, .45);
    }
    hline(b.x - 3, eave, b.w + 6, C.ink); hline(b.x - 2, eave + 1, b.w + 4, '#000000', .5);   // the eave's shadow on the wall
  }
  function windowAt(x, y, w, h, lit, wall) {
    rect(x - 1, y - 1, w + 2, h + 2, C.ink); rect(x, y, w, h, lit ? C.lit : C.glass);
    if (lit) { hline(x, y, w, C.litH); vline(x + (w >> 1), y, h, C.litS); glow(x + w / 2, y + h / 2, 11, .3); }
    else { vline(x + (w >> 1), y, h, C.ink); put(x + 1, y + 1, C.glassH); }
    hline(x - 2, y + h + 1, w + 4, shade(wall, 1.25)); hline(x - 2, y + h + 2, w + 4, C.ink);
  }
  function wall(b, st) {
    const y0 = G - b.h, R = rng(b.x * 7 + 3);
    if (b.kind === 'hall') {                                 // stone, with a big arch: the gateway
      for (let y = y0; y < G; y++) for (let x = b.x; x < b.x + b.w; x++) put(x, y, (y - y0) % 6 === 5 || ((x + ((y - y0) / 6 | 0) % 2 * 5) % 10 === 0) ? '#2e313c' : '#3e414d');
      vline(b.x + b.w, y0, b.h, C.ink); vline(b.x + b.w - 1, y0, b.h, '#30333e');
      const ax = b.x + 20, aw = 30, ah = 40, ay = G - ah;
      for (let y = 0; y < ah; y++) for (let x = 0; x < aw; x++) {
        const cx = x - aw / 2 + .5, r = aw / 2; if (y < r && cx * cx + (y - r) ** 2 > r * r) continue;
        const e = y < r ? r - Math.sqrt(cx * cx + (y - r) ** 2) : Math.min(x, aw - 1 - x);
        put(ax + x, ay + y, e < 1 ? C.ink : e < 3 ? '#565a68' : '#121319');
      }
      // through the arch: the road out of town, a lamp far off
      for (let y = G - 14; y < G; y++) hline(ax + 4, y, aw - 8, y % 3 ? '#1b1c24' : '#202129');
      rect(ax + 13, ay + 14, 3, 3, C.lit); glow(ax + 14, ay + 15, 8, .35);
      const bw = textW('hestia') + 8; rect(ax + aw / 2 - bw / 2, y0 + 6, bw, 9, C.ink); rect(ax + aw / 2 - bw / 2 + 1, y0 + 7, bw - 2, 7, '#e9dfc4');
      text('hestia', ax + aw / 2 - bw / 2 + 4, y0 + 8, '#2b2520'); glow(ax + aw / 2, y0 + 10, 16, .2, '255,230,170');
      for (const lx of [ax - 5, ax + aw + 4]) { vline(lx, G - 34, 5, C.ink); rect(lx - 2, G - 40, 5, 5, C.litH); rect(lx - 1, G - 39, 3, 3, '#ffffff'); glow(lx, G - 38, 14, .45); }
      return;
    }
    rect(b.x, y0, b.w, b.h, b.wall);
    for (let i = 0; i < b.w * b.h / 30; i++) put(b.x + Math.floor(R() * b.w), y0 + Math.floor(R() * b.h), shade(b.wall, .88));
    // timber framing: posts at the corners, a beam at the floor line, braces
    const floor = G - 40;
    vline(b.x, y0, b.h, C.beam); vline(b.x + 1, y0, b.h, C.beam); vline(b.x + b.w - 2, y0, b.h, C.beam); vline(b.x + b.w - 1, y0, b.h, C.beam);
    hline(b.x, floor, b.w, C.beam); hline(b.x, floor + 1, b.w, C.beam);
    if (b.h > 60) for (let i = 0; i < 8; i++) { put(b.x + 2 + i, floor - 1 - i, C.beam); put(b.x + b.w - 3 - i, floor - 1 - i, C.beam); }
    vline(b.x - 1, y0, b.h, C.ink); vline(b.x + b.w, y0, b.h, C.ink); vline(b.x + 2, y0, b.h, shade(b.wall, 1.18));
    // upper windows
    const n = Math.max(2, Math.floor(b.w / 24)), uy = y0 + 6, uh = Math.min(12, floor - uy - 6);
    for (let i = 0; i < n; i++) { const wx = b.x + Math.round((b.w - n * 10) / (n + 1) * (i + 1)) + i * 10; windowAt(wx, uy, 10, uh, st.win[i % st.win.length], b.wall); }
    // the door
    const dx = b.x + b.door, dw = 16, dh = 30, dy = G - dh;
    for (let y = 0; y < dh; y++) for (let x = 0; x < dw; x++) {
      if (y < 3 && (x < 3 - y || x > dw - 4 + y)) continue;
      const edge = x === 0 || x === dw - 1 || (y < 4 && (x <= 3 - y + 1 || x >= dw - 5 + y));
      put(dx + x, dy + y, edge ? C.ink : st.door ? (x > 5 ? C.lit : C.litS) : x % 5 === 2 ? C.woodS : x < 3 ? C.woodH : C.wood);
    }
    if (st.door) glow(dx + dw / 2, dy + dh / 2, 20, .5); else { put(dx + dw - 4, dy + 16, '#d9c48a'); hline(dx + 2, dy + 9, dw - 4, C.woodS); hline(dx + 2, dy + 20, dw - 4, C.woodS); }
    hline(dx - 2, G - 1, dw + 4, '#555865'); hline(dx - 2, G, dw + 4, C.ink);
    b.doorRect = [dx, dy, dw, dh];
    if (b.kind === 'house') { windowAt(b.x + b.w - 16, G - 26, 10, 12, st.win[0], b.wall); return; }
    // the shop window: wares lit when the service is up
    const wx = b.door > b.w / 2 ? b.x + 7 : b.x + b.door + 24, ww = b.w - 47, wy = G - 27, wh = 18;
    rect(wx - 2, wy - 2, ww + 4, wh + 5, shade(b.wall, 1.25)); rect(wx - 1, wy - 1, ww + 2, wh + 2, C.ink);
    rect(wx, wy, ww, wh, st.up ? '#3d3424' : C.glass);
    if (st.up) { glow(wx + ww / 2, wy + wh / 2, 20, .45); for (let i = 0; i < ww - 4; i += 6) rect(wx + 2 + i, wy + wh - 6 - (i % 12 ? 0 : 3), 4, i % 12 ? 4 : 7, ['#e8a317', '#c8b27a', '#d98a6a', '#ffd866'][i / 6 % 4]); hline(wx, wy, ww, C.litH); }
    else for (let i = 2; i < ww - 2; i += 9) put(wx + i, wy + 2, C.glassH);
    // a striped awning over it, seen from above: it sticks out over the pavement
    if (b.awn) { const ax = wx - 4, aw = ww + 8, ay = wy - 10;
      for (let y = 0; y < 8; y++) for (let x = 0; x < aw; x++) put(ax + x, ay + y, Math.floor(x / 4) % 2 ? b.awn[0] : shade(b.awn[1], st.up ? 1 : .7));
      for (let x = 0; x < aw; x += 4) { put(ax + x + 1, ay + 8, b.awn[0]); put(ax + x + 2, ay + 8, b.awn[0]); }
      hline(ax, ay - 1, aw, C.ink); vline(ax - 1, ay, 8, C.ink); vline(ax + aw, ay, 8, C.ink); hline(ax, ay, aw, C.rim, .7); }
    // the shop's board, lit when it's up: over the awning (so she never stands in front of it), else over the door
    if (b.name) { const tw = textW(b.name) + 6, sx = Math.round(b.awn ? wx + ww / 2 - tw / 2 : dx + dw / 2 - tw / 2), sy = b.awn ? wy - 21 : dy - 11;
      rect(sx - 1, sy - 1, tw + 2, 9, C.ink); rect(sx, sy, tw, 7, st.up ? '#e9dfc4' : '#77746c'); text(b.name, sx + 3, sy + 1, st.up ? '#2b2520' : '#3b3a36');
      if (st.up) glow(sx + tw / 2, sy + 3, 14, .25, '255,230,170'); }
  }
  function building(b, st) { roof(b); wall(b, st);
    if (b.attics) for (const [ax, ay] of b.attics) { rect(ax - 1, ay - 1, 7, 6, C.ink); rect(ax, ay, 5, 4, st.attic ? C.lit : C.glass); if (st.attic) glow(ax + 2, ay + 2, 8, .3); }
  }
  // the square: a strip of flagstones along the shop fronts, then cobbles
  function square() {
    for (let y = G; y < GH; y++) for (let x = 0; x < GW; x++) {
      if (y < G + 8) { put(x, y, (x + (y > G + 3 ? 5 : 0)) % 10 === 0 || y === G + 4 ? C.flagJ : C.flag); continue; }
      if (y === G + 8) { put(x, y, C.curb); continue; }
      const row = Math.floor((y - G - 9) / 4), off = (row % 2) * 3, xx = (x + off) % 6, yy = (y - G - 9) % 4;
      put(x, y, xx === 5 || yy === 3 ? C.cobJ : yy === 0 ? C.cobH : C.cob);
    }
    // a worn path across the middle: slightly lighter stones
    for (let y = G + 20; y < G + 30; y++) for (let x = 0; x < GW; x++) if ((x * 7 + y * 13) % 11 < 2) put(x, y, '#363946');
  }
  // the fountain: a round basin seen from above, water that ripples, a jet that falls back
  const FT = { x: 196, y: 172, rx: 30, ry: 13 };
  function fountainBack(f) {
    ellipse(FT.x, FT.y, FT.rx, FT.ry, (x, y, d) => put(x, y, d > .78 ? (y < FT.y ? C.stoneH : C.stone) : C.water));
    ellipse(FT.x, FT.y, FT.rx - 4, FT.ry - 3, (x, y, d, dx, dy) => {
      const ring = Math.hypot(dx / (FT.rx - 4), dy / (FT.ry - 3)), ph = (ring * 3 - f / 6) % 1;
      if (ph < .12 && ring > .25) put(x, y, C.waterH); else if ((dx * 3 + dy * 7 + f) % 32 === 0) put(x, y, C.waterL);
    });
    glow(FT.x, FT.y, 26, .12, '140,190,210');
  }
  function fountainFront(f) {
    // the basin's near lip and wall (drawn over anyone standing behind it), the column and the jet
    for (let x = -FT.rx; x <= FT.rx; x++) { const yy = Math.round(FT.ry * Math.sqrt(1 - (x / FT.rx) ** 2)); for (let k = 0; k < 6; k++) put(FT.x + x, FT.y + yy - 1 + k, k < 2 ? C.stoneH : k === 5 ? C.ink : k % 2 ? C.stoneS : C.stone); }
    for (let x = -FT.rx; x <= FT.rx; x++) { const yy = Math.round(FT.ry * Math.sqrt(1 - (x / FT.rx) ** 2)); put(FT.x + x, FT.y - yy, C.ink); }
    rect(FT.x - 3, FT.y - 16, 7, 18, C.stone); vline(FT.x - 3, FT.y - 16, 18, C.stoneH); vline(FT.x + 3, FT.y - 16, 18, C.stoneS);
    vline(FT.x - 4, FT.y - 16, 18, C.ink); vline(FT.x + 4, FT.y - 16, 18, C.ink); rect(FT.x - 6, FT.y - 18, 13, 3, C.stoneH); hline(FT.x - 6, FT.y - 19, 13, C.ink);
    // water: a fountain head that arcs out four ways and drops back into the basin
    for (const s of [-1, 1]) for (const lane of [0, 1]) for (let k = 0; k < 7; k++) {
      const u = ((k / 7) + f / 16 + lane * .5) % 1, x = FT.x + s * (2 + u * (lane ? 14 : 20)), y = FT.y - 20 - Math.sin(u * Math.PI) * 6 + u * u * (lane ? 14 : 18);
      put(x, y, u < .3 ? C.waterL : C.waterH);
    }
    put(FT.x, FT.y - 21, C.waterL); put(FT.x, FT.y - 22, '#ffffff'); glow(FT.x, FT.y - 20, 10, .15, '170,210,225');
  }
  // market stalls: a counter, goods, a striped canopy seen from above, a hanging globe; the seller stands behind
  const STALLS = [
    { x: 10, y: 178, w: 46, awn: ['#7a3138', '#b9ad95'], goods: ['#d9583f', '#e8a33a', '#8bbf5a', '#d9583f'], seller: { coat: '#5a6a4a', hair: '#4a2f24', kind: 'dress' } },
    { x: 336, y: 168, w: 46, awn: ['#2f5e52', '#b9ad95'], goods: ['#c9a86a', '#e6dcc0', '#9a6a4a', '#c9a86a'], seller: { coat: '#6b4a5a', hair: '#ccc4b4', hat: '#2a2830' } },
  ];
  function stall(s, t) {
    // the counter: front face and top
    rect(s.x, s.y - 10, s.w, 10, C.wood); hline(s.x, s.y - 10, s.w, C.woodH); for (let x = s.x + 5; x < s.x + s.w; x += 9) vline(x, s.y - 9, 9, C.woodS);
    rect(s.x, s.y - 16, s.w, 6, '#3a2f2c'); vline(s.x - 1, s.y - 16, 16, C.ink); vline(s.x + s.w, s.y - 16, 16, C.ink); hline(s.x, s.y, s.w, C.ink);
    s.goods.forEach((g, i) => { for (let k = 0; k < 5; k++) { const gx = s.x + 3 + i * 11 + (k % 3) * 3, gy = s.y - 15 + (k > 2 ? 2 : 0); rect(gx, gy, 2, 2, g); put(gx, gy, shade(g, 1.3)); } });
    // the canopy on four poles, over the counter (drawn later, so it covers the seller's head)
    s.canopy = () => {
      const top = s.y - 64; vline(s.x, top + 6, 48, C.iron); vline(s.x + s.w - 1, top + 6, 48, C.iron);
      for (let y = 0; y < 14; y++) for (let x = -3; x < s.w + 3; x++) put(s.x + x, top + y, Math.floor((x + 3) / 5) % 2 ? s.awn[0] : s.awn[1]);
      for (let x = -3; x < s.w + 3; x += 5) { put(s.x + x + 1, top + 14, s.awn[0]); put(s.x + x + 2, top + 14, s.awn[0]); put(s.x + x + 3, top + 15, s.awn[0]); }
      hline(s.x - 3, top - 1, s.w + 6, C.ink); hline(s.x - 3, top, s.w + 6, C.rim, .7); vline(s.x - 4, top, 14, C.ink); vline(s.x + s.w + 3, top, 14, C.ink);
      const lx = s.x + s.w / 2; vline(lx, top + 15, 3, C.ink); rect(lx - 2, top + 18, 5, 4, C.litH); rect(lx - 1, top + 19, 3, 2, '#ffffff'); glow(lx, top + 20, 18, .5);
    };
  }
  // street lamps: an iron post with a glowing globe and its pool of light
  const LAMPS = [[70, 132], [202, 128], [130, 200], [292, 200], [400, 132]];
  function lampPool([x, y]) { ellipse(x, y + 1, 26, 8, (px, py, d) => put(px, py, '#3d3a30', (1 - d) * .9)); }
  function lamp([x, y], t) {
    const top = y - 46; vline(x, top + 5, 46 - 5, C.iron); vline(x + 1, top + 5, 46 - 5, C.ironH); rect(x - 2, y - 3, 6, 3, C.iron); hline(x - 3, top + 5, 8, C.iron);
    ellipse(x, top, 4, 4, (px, py, d) => put(px, py, d > .7 ? C.iron : d > .3 ? C.litH : '#ffffff'));
    glow(x, top, 30, .55);
    for (let m = 0; m < 2; m++) { const a = TAU * Fn / (m ? 32 : 24) + m * 2.1 + x; put(x + Math.cos(a) * (6 + m * 2), top + Math.sin(a * 2) * (4 + m), '#d9d4c3'); }
  }
  // festoon lights strung over the square between the lamps, high up
  function festoon(pts, seed, t) {
    for (let s_ = 0; s_ < pts.length - 1; s_++) {
      const [x0, y0] = pts[s_], [x1, y1] = pts[s_ + 1], n = Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0));
      for (let i = 0; i <= n; i++) {
        const u = i / n, x = Math.round(x0 + (x1 - x0) * u), y = Math.round(y0 + (y1 - y0) * u + Math.sin(u * Math.PI) * 9);
        put(x, y, C.ink);
        if (i % 8 === 4) { const warm = (i / 8 + seed) % 3 !== 0; if (hash(i + seed * 50, Math.floor(Fn / 6)) > .95) { put(x, y + 1, '#6b5523'); continue; }
          put(x, y + 1, warm ? C.lit : '#ffffff'); glow(x, y + 1, 6, .4, warm ? '255,200,90' : '230,235,255'); }
      }
    }
  }
  // the near row: roofs only (their fronts face away from us); anyone walking past at the bottom goes behind them
  function nearRoofs(t) {
    for (const r of NEAR) {
      for (let y = r.top; y < GH; y++) for (let x = r.x; x < r.x + r.w; x++) { const row = (y - r.top) % 5; put(x, y, row === 4 ? shade(r.c[0], .7) : (x + (((y - r.top) / 5 | 0) % 2) * 3) % 7 === 0 ? shade(r.c[0], .85) : r.c[0]); }
      hline(r.x, r.top, r.w, C.rim); hline(r.x, r.top - 1, r.w, C.ink); vline(r.x - 1, r.top, GH - r.top, C.ink); vline(r.x + r.w, r.top, GH - r.top, C.ink);
      // the far slope's back eave casts a thin shadow on the square in front of it
      for (let x = r.x; x < r.x + r.w; x++) { put(x, r.top - 2, '#000000', .5); put(x, r.top - 3, '#000000', .25); }
    }
    // chimneys and a lit skylight
    rect(40, 212, 8, 12, '#3a3036'); hline(39, 211, 10, C.ink); vline(39, 212, 12, C.rim);
    rect(330, 218, 9, 7, C.ink); rect(331, 219, 7, 5, C.lit); glow(334, 221, 10, .35);
    rect(380, 211, 8, 11, '#2c3140'); hline(379, 210, 10, C.ink); vline(379, 211, 11, C.rim);
  }
  function cat(x, y, t) {
    const tail = [[[9, 3], [10, 2], [11, 1], [11, 0]], [[9, 3], [10, 3], [11, 2], [12, 1]], [[9, 3], [10, 2], [10, 1], [10, 0]]][Math.floor(Fn / 6) % 4 === 3 ? 1 : Math.floor(Fn / 16) % 2 ? 2 : 0];
    tail.forEach(([dx, dy]) => put(x + dx + 1, y + dy - 1, '#101116'));
    sprite(['k.......k.', 'kk.....kk.', 'kkk...kkk.', '.kkkkkkkkk', '..kkkkkkk.', '..k.k.k.k.'], x, y, { k: '#101116', O: '#3a3e4c' });
    if (Math.floor(Fn / 48) % 4 !== 3 || Fn % 48 > 1) { put(x + 1, y + 2, C.lit); put(x + 8, y + 2, C.lit); }
  }

  // ======================= the townsfolk: her proportions, four ways round =======================
  const HEADS = {
    side: ['....hhhhhh......', '..hhhhhhhhhh....', '.hhhhhhhhhhhh...', '.hhhhhhhhhhhhh..', 'hhhhhhhhhhhhhh..', 'hhhhhhhhhhffhh..', 'hhhhhhfffffffh..',
      'hhhhhfffffffff..', 'hhhhhffffffeff..', 'hhhhhffffffeff..', '.hhhhfffffffff..', '.hhhhffffffffF..', '..hhhfffffffF...', '....hFFFFFFF....'],
    front: ['.....hhhhhh.....', '...hhhhhhhhhh...', '..hhhhhhhhhhhh..', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhffhhhhhh.',
      '.hhhffffffffhhh.', '.hhffffffffffhh.', '.hhffeffffeffhh.', '.hhffeffffeffhh.', '..hffffffffffh..', '...ffffffffFF...', '.....FFFFFF.....'],
    back: ['.....hhhhhh.....', '...hhhhhhhhhh...', '..hhhhhhhhhhhh..', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.',
      '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '.hhhhhhhhhhhhhh.', '..hhhhhhhhhhhh..', '...hhhhhhhhhh...', '.....FFFFFF.....'],
  };
  function folkRows(view, { kind = 'coat', hat = false, step = null, blink = false }) {
    const child = kind === 'child', tall = child ? 34 : 43, Wd = 16, side = view === 'side';
    const rows = Array.from({ length: tall }, () => Array(Wd).fill('.'));
    const P_ = (x, y, c) => { if (rows[y] && x >= 0 && x < Wd) rows[y][x] = c; };
    const bob = step !== null && step % 2 === 1 ? 1 : 0;
    HEADS[view].forEach((r, y) => [...r].forEach((c, x) => c !== '.' && P_(x, y + bob, c === 'e' && blink ? 'f' : c)));
    if (blink && view !== 'back') { if (side) P_(11, 9 + bob, 'e'); else { P_(5, 10 + bob, 'e'); P_(10, 10 + bob, 'e'); } }
    if (side) P_(11, 12 + bob, 'm'); else if (view === 'front') { P_(7, 12 + bob, 'm'); P_(8, 12 + bob, 'm'); }
    if (hat) { for (let x = 0; x <= 15; x++) P_(x, 3 + bob, 'k'); for (let y = 0; y < 3; y++) for (let x = 3; x <= 11; x++) P_(x, y + bob, 'k'); for (let x = 3; x <= 11; x++) P_(x, 2 + bob, 'K'); }
    if (kind === 'dress' && view === 'back') for (let y = 13; y < 21; y++) for (let x = 3; x <= 12; x++) P_(x, y + bob, 'h');   // long hair down her back
    const neck = 14, torsoEnd = child ? 22 : 27, hemEnd = kind === 'dress' ? 38 : child ? 25 : 32;
    P_(7, neck + bob, 'F'); P_(8, neck + bob, 'F');
    for (let y = neck + 1; y <= hemEnd; y++) {
      const flare = y > torsoEnd ? Math.min(2, Math.round((y - torsoEnd) / (kind === 'dress' ? 4 : 2))) : 0;
      const sh = y === neck + 1 ? 1 : 0, x0 = 4 - flare + sh, x1 = 11 + flare - sh;
      for (let x = x0; x <= x1; x++) {
        if (kind === 'dress' && view === 'back' && y < 21 + bob && x >= 3 && x <= 12) continue;
        const shadow = x >= x1 - (side ? 1 : 0), seam = kind !== 'dress' && y > neck + 2 && y < torsoEnd && (side ? x === 8 : view === 'front' && (x === 7 || x === 8));
        P_(x, y + bob, shadow || seam ? 'C' : 'c');
      }
    }
    if (kind !== 'dress') for (let x = 4; x <= 11; x++) P_(x, (child ? 20 : 23) + bob, 'b');
    const hy = (child ? 21 : 24) + bob;
    if (side) { P_(12, hy, 'f'); P_(12, hy + 1, 'F'); }
    else { P_(3, hy, view === 'back' ? 'F' : 'f'); P_(3, hy + 1, 'F'); P_(12, hy, 'F'); P_(12, hy + 1, 'F'); }
    const legTop = hemEnd + 1 + bob, foot = tall - 1;
    if (side) {
      const sw = step === null ? [0, 0] : [[2, -2], [0, 0], [-2, 2], [0, 0]][step % 4];
      for (const [k, lx] of [[0, 6], [1, 9]]) {
        for (let y = legTop; y < foot; y++) { const u = (y - legTop) / Math.max(1, foot - legTop); const x = Math.round(lx + sw[k] * u); P_(x, y, 'l'); P_(x + 1, y, k ? 'L' : 'l'); }
        const fx = Math.round(lx + sw[k]); P_(fx, foot, 'B'); P_(fx + 1, foot, 'B'); P_(fx + 2, foot, 'B');
      }
    } else {
      // seen from in front or behind, a step goes into depth: the lifted foot rises a pixel
      const lift = step === null ? [0, 0] : [[1, 0], [0, 0], [0, 1], [0, 0]][step % 4];
      for (const [k, lx] of [[0, 5], [1, 9]]) {
        const fy = foot - lift[k];
        for (let y = legTop; y < fy; y++) { P_(lx, y, 'l'); P_(lx + 1, y, 'L'); }
        P_(lx, fy, 'B'); P_(lx + 1, fy, 'B');
      }
    }
    return rows.map(r => r.join(''));
  }
  function person(x, foot, { view = 'side', coat, hat = null, face = '#d9b8a0', hair = '#2a2224', lantern = false, flip = 1, step = null, kind = 'coat', blink = false, crop = null }) {
    let rows = folkRows(view, { kind, hat: !!hat, step, blink });
    if (flip < 0) rows = rows.map(r => [...r].reverse().join(''));
    if (crop) rows = rows.slice(0, crop);
    const pal = { h: hair, f: face, F: shade(face, .82), e: '#1a1a1a', m: '#a8645c', c: coat, C: shade(coat), b: shade(shade(coat)), l: '#2a2b33', L: '#1f2027', B: '#121317', k: hat || '#000', K: '#3a3a46', O: C.ink };
    const tall = view && kind === 'child' ? 34 : 43;
    sprite(rows, x - 8, foot - tall + 1, pal, { rim: C.rim, rimChars: 'hcCk' });
    if (lantern) { const lx = x + (view === 'side' ? 6 * flip : -5), ly = foot - 18; vline(lx, ly - 3, 3, C.ink); rect(lx - 1, ly, 3, 4, C.litH); glow(lx, ly + 2, 12, .45); }
  }
  // Hestia, from walker.js; what she carries sits in her near hand
  const letter = (x, y) => sprite(['wwwww', 'wWwWw', 'wwWww'], x, y, { w: '#ecedf0', W: '#aeb0ba', O: C.ink });
  function her(cx, foot, opts) {
    const rows = Walker.build(opts.view || 'q3', opts), x0 = cx - 22, y0 = foot - Walker.FOOT - 1;
    // her own soft shadow on the ground
    ellipse(cx, foot, 9, 2, (x, y) => put(x, y, '#000000', .45));
    sprite(rows, x0, y0, Hestia.PAL, { rim: C.rim, rimChars: 'jhH' });
    if (opts.carry && rows.hand) letter(x0 + rows.hand[0] - 2, y0 + rows.hand[1] - 2);
  }
  const shadow = (x, foot) => ellipse(x, foot, 8, 2, (px, py) => put(px, py, '#000000', .4));

  // ======================= the story: one seamless loop =======================
  // ollama is up and Hestia has just come out of it. A request flies out of the hall's tower to her; she carries it
  // across the square to comfyui and knocks; comfyui wakes while ollama, left idle, dozes off. Then the same the other
  // way, comfyui -> ollama, so the last frame meets the first.
  const FR = 70, STRIDE = 13.2 / 8, VY = 1.2;      // ms per frame; px per frame walking across, and up or down
  const LANE = 140, DOOR_Y = G + 6;                 // the line she walks along; where she stands at a door
  const A = by('ollama'), B = by('comfyui');
  const AX = doorX(A) - 6, BX = doorX(B) - 6;       // where she stands to knock (her fist lands on the door)
  const DOWN = Math.ceil((LANE - DOOR_Y) / VY), ACROSS = Math.round(Math.abs(BX - AX) / STRIDE);
  const PH = { plane: 16, catch: 4, down: DOWN, across: ACROSS, up: DOWN, knock: 14, wake: 22, up2: 28 };
  const HALF = Object.values(PH).reduce((a, b) => a + b, 0), FRAMES = Math.ceil(HALF * 2 / 24) * 24, P = FRAMES * FR;
  const HALF_F = FRAMES / 2;                         // pad: each half gets the same length
  function beat(f) {                                 // where in a half we are: [phase, frames into it]
    let acc = 0; for (const [k, n] of Object.entries(PH)) { if (f < acc + n) return [k, f - acc]; acc += n; } return ['up2', f - acc + PH.up2];
  }
  // a half: from door `from` to door `to`; dir is +1 walking right
  function story(f, from, to) {
    const [ph, k] = beat(f), dir = Math.sign(to - from), hall = by('hestia').window;
    const o = { foot: DOOR_Y, x: from, opts: { view: 'q3', head: 'front', face: 'smile', dir } };
    const lead = { plane: null, knock: null };
    if (ph === 'plane') {
      const u = k / PH.plane; o.opts = { view: 'q3', head: 'front', dir, face: u > .4 ? 'up' : u > .2 && u < .3 ? 'blink' : 'smile' };
      lead.plane = { u, x0: hall[0], y0: hall[1], x1: from + 6 * dir, y1: DOOR_Y - 24 };
    } else if (ph === 'catch') o.opts = { view: 'q3', dir, carry: true, face: 'open' };
    else if (ph === 'down') { o.foot = Math.min(LANE, DOOR_Y + k * VY); o.opts = { view: 'front', step: k % 8, face: 'open', carry: true }; }
    else if (ph === 'across') { o.foot = LANE; o.x = Math.round(from + dir * k * STRIDE); o.opts = { view: 'q3', step: k % 8, dir, carry: true, face: k % 40 === 39 ? 'blink' : 'open' }; }
    else if (ph === 'up') { o.x = to; o.foot = Math.max(DOOR_Y, LANE - k * VY); o.opts = { view: 'back', step: k % 8, carry: true }; }
    else if (ph === 'knock') { o.x = to; const kk = [0, 1, 1, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0][k]; o.opts = { view: 'back', pose: 'knock', k: kk }; lead.knock = kk ? k : null; }
    else if (ph === 'wake') { o.x = to; o.opts = { view: 'back' }; }
    else { o.x = to; o.opts = { view: 'q3', head: 'front', dir: -dir, face: k > 18 && k < 21 ? 'blink' : 'smile' }; }
    return { her: o, ...lead, ph, k };
  }
  // how awake each shop is at frame F of the loop: windows light one by one as it wakes, go dark one by one as it dozes
  function svc(F) {
    const half = Math.floor(F / HALF_F), f = F % HALF_F, [ph, k] = beat(f);
    const wakeAt = PH.plane + PH.catch + PH.down + PH.across + PH.up + PH.knock;     // frames into the half
    const waking = half === 0 ? 'comfyui' : 'ollama', dozing = half === 0 ? 'ollama' : 'comfyui';
    const into = f - wakeAt, sleepAt = PH.plane + PH.catch + PH.down + Math.round(PH.across * .4), sl = f - sleepAt;
    const up = { up: true, door: false, win: [true, true, true], attic: true, zz: false };
    const st = {};
    st[waking] = into < 0 ? { up: false, door: false, win: [false, false, false], attic: false, zz: true }
      : { up: into >= PH.wake, door: into < PH.wake, win: [into > 4, into > 9, into > 14], attic: into > 18, zz: false };
    st[dozing] = sl < 0 ? up : { up: sl < 10, door: false, win: [sl < 4, sl < 13, sl < 8], attic: sl < 16, zz: sl > 16 };
    void ph; void k;
    return st;
  }
  function plane(p) {
    const { u, x0, y0, x1, y1 } = p, e = inOut(u);
    const x = x0 + (x1 - x0) * e, y = y0 + (y1 - y0) * e - Math.sin(u * Math.PI) * 26, ground = (y0 + 60) + (y1 + 24 - y0 - 60) * e;
    // its shadow on the ground below, then the plane, then a little trail
    if (ground > G) ellipse(Math.round(x), Math.round(ground), 3, 1, (px, py) => put(px, py, '#000000', .5));
    const flip = x1 < x0 ? -1 : 1, rows = ['OOO......', '.OwwOO...', '..OwwwwOO', '.OssOO...', 'OOO......'].map(r => r.replace(/O/g, '.'));
    sprite(flip > 0 ? rows : rows.map(r => [...r].reverse().join('')), Math.round(x - 4), Math.round(y - 2), { w: '#ecedf0', s: '#aeb0ba', O: C.ink });
    for (let k = 1; k < 6; k++) { const u2 = clamp(u - k * .045), e2 = inOut(u2); put(x0 + (x1 - x0) * e2, y0 + (y1 - y0) * e2 - Math.sin(u2 * Math.PI) * 26, '#666a79', 1 - k / 6); }
  }
  // her magic on the door as she knocks: small gold rings that open out
  function knockMagic(b, k) {
    const [dx, dy, dw] = b.doorRect, cx = dx + dw / 2, cy = dy + 12;
    ring(cx, cy, 3 + (k % 4) * 2, 1 - (k % 4) * .25, 'Y', true); spark('s', cx, cy);
  }
  function zees(b, t) {
    const x = b.x + b.w - 14, y = G - b.h - b.d + 4, u = ((Fn + b.x) % 32) / 32;
    zee(u < .45 ? 's' : 'm', x + u * 4 + Math.sin(u * 5), y - u * 14, u < .6 ? 'z' : 'q');
  }

  // the crowd. Walkers wrap, and each covers a whole number of laps per loop so the GIF loops without a jump.
  const laps = (span, speed) => Math.max(1, Math.round(speed * FRAMES / span)) * span / FRAMES;
  const SPAN_X = GW + 48, SPAN_Y = 216;
  const WALKERS = [
    { h: true, y: 164, x0: 300, v: -laps(SPAN_X, 1.5), o: { coat: '#4e5466', hat: '#2b2a33', lantern: true } },
    { h: true, y: 152, x0: 40, v: laps(SPAN_X, 1.3), o: { coat: '#6b4a5a', hair: '#6b4a3a', kind: 'dress' } },
    { h: true, y: 156, x0: 70, v: laps(SPAN_X, 1.3), o: { coat: '#3f5257', hair: '#c9a96a', kind: 'child' } },
    { h: true, y: 190, x0: 380, v: -laps(SPAN_X, 1.6), o: { coat: '#7a5a3a', hair: '#1c1c22', lantern: true } },
    { h: true, y: 198, x0: 150, v: laps(SPAN_X, 1.8), o: { coat: '#4a5a4e', hat: '#1f2027' } },
    { h: true, y: 204, x0: 120, v: laps(SPAN_X, 1.4), o: { coat: '#5a4d55', hair: '#2a1e1a', kind: 'dress' } },
    { h: false, x: 214, y0: 60, v: laps(SPAN_Y, 1.1), o: { coat: '#6a5a4a', hair: '#3a2a22' } },           // up the cross street and down
    { h: false, x: 226, y0: 180, v: -laps(SPAN_Y, 1.0), o: { coat: '#4a4e66', hair: '#8a6a4a', kind: 'dress' } },
  ];
  const IDLE = [
    // two neighbours talking by the fountain; a child watching it
    { x: 262, foot: 186, o: { coat: '#5e4a3e', hat: '#2a2830', flip: 1 }, talk: 0 },
    { x: 280, foot: 186, o: { coat: '#4f5a6a', hair: '#5a3a2a', kind: 'dress', flip: -1 }, talk: 1 },
    { x: 154, foot: 180, o: { coat: '#7a4a4a', hair: '#c9a96a', kind: 'child', flip: 1 } },
  ];

  // every clock below counts whole frames and divides the loop's length (FRAMES is a multiple of 24 and 384 here)
  let Fn = 0;
  window.P = P;
  window.render = t => {
    t = ((t % P) + P) % P; clearFx();
    const F = Math.floor(t / FR); Fn = F; const half = Math.floor(F / HALF_F), f = F % HALF_F;
    const S_ = half === 0 ? story(f, AX, BX) : story(f, BX, AX), st = svc(F);
    const states = { ...st, hestia: {}, whisper: { up: true, win: [false, true, true], attic: false }, piper: { up: false, win: [false, true, false], attic: false, zz: true },
      undefined: { win: [true, F % 96 > 64], attic: true } };
    sky(t); beyond();
    // everyone on the ground, sorted by where their feet are; buildings of the back row sort at their ground line
    const items = [];
    items.push({ y: 40, draw: () => crossStreet() });
    for (const b of BACK) items.push({ y: G, draw: () => { building(b, states[b.name] || states.undefined); if ((states[b.name] || {}).zz) zees(b, t); } });
    items.push({ y: G + .5, draw: () => { square(); LAMPS.forEach(lampPool);
      for (const b of BACK) { const s = states[b.name]; if (s && s.up && b.awn) ellipse(b.x + b.w / 2, G + 6, 26, 5, (x, y, d) => put(x, y, '#4a4232', (1 - d) * .7)); if (s && s.door) ellipse(doorX(b), G + 4, 12, 4, (x, y, d) => put(x, y, '#6b5a34', (1 - d))); }
      fountainBack(F); } });
    for (const w of WALKERS) {
      if (w.h) { const d = w.v * F, x = ((w.x0 + d) % SPAN_X + SPAN_X) % SPAN_X - 24, step = Math.floor(Math.abs(d) / 2) % 4;
        items.push({ y: w.y, draw: () => { shadow(Math.round(x), w.y); person(Math.round(x), w.y, { ...w.o, flip: Math.sign(w.v), step }); } }); }
      else { const d = w.v * F, y = ((w.y0 + d) % SPAN_Y + SPAN_Y) % SPAN_Y + 44, step = Math.floor(Math.abs(d) / 2) % 4;
        items.push({ y, draw: () => { shadow(w.x, Math.round(y)); person(w.x, Math.round(y), { ...w.o, view: w.v < 0 ? 'back' : 'front', step }); } }); }
    }
    for (const p of IDLE) {
      const talking = p.talk !== undefined && Math.floor(F / 12 + p.talk * 2) % 4 === 0;
      items.push({ y: p.foot, draw: () => { if (!p.behindFountain) shadow(p.x, p.foot); person(p.x, p.foot, { ...p.o, step: talking ? 1 : null, blink: hash(p.x, Math.floor(F / 3)) > .93 }); } });
    }
    for (const s of STALLS) {
      items.push({ y: s.y - 12, draw: () => person(s.x + s.w / 2, s.y - 8, { ...s.seller, view: 'front', blink: hash(s.x, Math.floor(F / 3)) > .94 }) });
      items.push({ y: s.y, draw: () => stall(s, t) });
    }
    items.push({ y: FT.y + FT.ry + 4, draw: () => fountainFront(F) });
    for (const L of LAMPS) items.push({ y: L[1], draw: () => lamp(L, t) });
    items.push({ y: S_.her.foot + .1, draw: () => her(S_.her.x, S_.her.foot, S_.her.opts) });
    items.sort((a, b) => a.y - b.y).forEach(i => i.draw());
    for (const s of STALLS) s.canopy();
    // strung along the shop fronts above head height, and across the lower square between the lamps
    festoon([[72, 52], [154, 54]], 0, t); festoon([[236, 54], [318, 60], [416, 52]], 1, t);
    festoon([[0, 146], [130, 154]], 2, t); festoon([[130, 154], [292, 154]], 0, t); festoon([[292, 154], [400, 86]], 1, t);
    nearRoofs(t); cat(352, 199 + 1, t);
    if (S_.plane) plane(S_.plane);
    if (S_.knock !== null) knockMagic(half === 0 ? B : A, S_.knock);
    flushFx();
  };
}
