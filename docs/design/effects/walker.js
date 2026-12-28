// Hestia, turned: a rig that is not mirrored, so she can face three-quarters, side-on or away, and walk.
// Draft for the effects prototypes (docs/design/effects); same palette and auto-outline as hestia.js, which it needs.
//
//   Walker.build(view, opts) -> rows   view: 'q3' (three-quarter front) | 'side' | 'back' (three-quarter back)
//     opts: { step: 0..7 walk frame or null to stand, face, sway, dir: 1 right | -1 left }
//   Walker.W, Walker.H, Walker.FOOT (y of the soles)
//
// Built in her original coordinates (hestia.js rows, +OY so the canvas has room), facing right; dir -1 flips at the end.
// Head: drawn per view. Body, arms, legs and tails: drawn from a few measurements, so the walk can move them.
window.Walker = (() => {
  const W = 44, H = 58, OY = 8, CX = 22, FOOT = 45 + OY;
  const HEAD = {
    q3: [
      '....jjjjjj....',
      '..jjhhhhhhjj..',
      '.jhhhhHHHHHhj.',
      'jhhhHHhhhhhHhj',
      'jhhhhhhhhhhhhj',
      'jhhhhhhhhhhhhj',
      'jhhhhhhfhhhhfj',
      'jhhhhhffhhhffj',
      'jhhhhffffffffj',
      'jhhhhffffffffj',
      'jhhhhffffffffj',
      'jhhhhffffffffj',
      'jhhhhffffffff.',
      '.jhhhffffffff.',
      '..jjhhfffffF..',
      '.....jFFFFj...',
    ],
    side: [
      '....jjjjj.....',
      '..jjhhhhhjj...',
      '.jhhhHHHHhhj..',
      'jhhHHhhhhhhhj.',
      'jhhhhhhhhhhhhj',
      'jhhhhhhhhhhhhj',
      'jhhhhhhhhhhfhj',
      'jhhhhhhhhhffhj',
      'jhhhhhhhhffffj',
      'jhhhhhhhfffff.',
      'jhhhhhhhfffff.',
      'jhhhhhhhffffff',
      'jhhhhhhhfffff.',
      '.jhhhhhhfffff.',
      '..jhhhhhffffF.',
      '....jjjFFFF...',
    ],
    back: [
      '....jjjjjj....',
      '..jjhhhhhhjj..',
      '.jhhhHHjHHhhj.',
      'jhhHHhhjhhHHhj',
      'jhhhhhhjhhhhhj',
      'jhhhhhhjhhhhhj',
      'jhhhhhhjhhhhhj',
      'jhhhhhhjhhhhhj',
      'jhhhhhhjhhhhhj',
      'jhhhhhhjhhhhFj',
      'jhhhhhhjhhhhFj',
      'jhhhhhhjhhhFFj',
      'jhhhhhhjhhhFF.',
      '.jhhhhhjhhhFF.',
      '..jhhhhhhhFF..',
      '....jjjjjj....',
    ],
  };
  // faces drawn onto a view's head: [x, y, str] runs in head coordinates (rows 9-12 are the eye rows)
  const FACES = {
    q3: {
      open: [[6, 9, 'ee'], [6, 10, 'wb'], [6, 11, 'bB'], [6, 12, 'cb'], [11, 9, 'ee'], [11, 10, 'b'], [11, 11, 'B'], [11, 12, 'c'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
      blink: [[6, 11, 'ee'], [11, 11, 'e'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
      shock: [[6, 9, 'ee'], [6, 10, 'wc'], [6, 11, 'cB'], [6, 12, 'cc'], [11, 9, 'ee'], [11, 10, 'w'], [11, 11, 'B'], [11, 12, 'c'], [9, 14, 'nn'], [9, 15, 'nn']],
      worry: [[6, 8, 'e'], [7, 7, 'e'], [12, 8, 'e'], [11, 7, 'e'], [6, 10, 'ee'], [6, 11, 'bB'], [6, 12, 'cb'], [11, 10, 'ee'], [11, 11, 'B'], [11, 12, 'c'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
      strain: [[6, 10, 'e'], [7, 11, 'e'], [6, 12, 'e'], [12, 10, 'e'], [11, 11, 'e'], [12, 12, 'e'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
      smile: [[7, 10, 'e'], [6, 11, 'e'], [8, 11, 'e'], [11, 10, 'e'], [12, 11, 'e'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
      up: [[6, 9, 'ee'], [6, 10, 'Bb'], [6, 11, 'wb'], [6, 12, 'cc'], [11, 9, 'ee'], [11, 10, 'B'], [11, 11, 'b'], [11, 12, 'c'], [5, 13, 'p'], [12, 13, 'p'], [9, 14, 'mm']],
    },
    side: {
      open: [[11, 9, 'ee'], [11, 10, 'b'], [11, 11, 'B'], [11, 12, 'c'], [10, 13, 'p'], [12, 14, 'm']],
      blink: [[11, 11, 'ee'], [10, 13, 'p'], [12, 14, 'm']],
      smile: [[11, 10, 'e'], [12, 11, 'e'], [10, 11, 'e'], [10, 13, 'p'], [12, 14, 'm']],
      up: [[11, 9, 'ee'], [11, 10, 'B'], [11, 11, 'b'], [11, 12, 'c'], [10, 13, 'p'], [12, 14, 'm']],
    },
    back: { open: [], blink: [], smile: [], up: [] },
    front: { open: [], blink: [], smile: [], up: [] },
  };
  // the bows where the tails are tied: [x, y, rows] in head coordinates, near one drawn over the head, far one under
  const BOWS = {
    front: { near: [-4, 1, ['tt.', 'trt', 'tt.']], far: [14, 1, ['.tt', 'trt', '.tt']] },
    q3: { near: [-3, 1, ['tt.', 'trt', 'tt.']], far: [13, 0, ['t', 'r']] },
    side: { near: [0, 1, ['tt.', 'trt', 'tt.']], far: null },
    back: { near: [-3, 1, ['tt.', 'trt', 'tt.']], far: [14, 1, ['.tt', 'trt', '.tt']] },
  };
  // per view: how far the body is turned (0 front .. 1 side), the head's x, where each tail hangs from
  const VIEW = {
    front: { turn: 0, hx: CX - 7, tails: { near: CX - 10, far: CX + 9 } },
    q3: { turn: .5, hx: CX - 6, tails: { near: CX - 9, far: CX + 5 } },
    side: { turn: 1, hx: CX - 6, tails: { near: CX - 5, far: CX - 3 } },
    back: { turn: .5, hx: CX - 7, tails: { near: CX - 9, far: CX + 8 } },
  };
  // the walk: 8 frames, contact - down - passing - up, twice. Feet are x offsets from the hip and a lift; bob is the body.
  const WALK = [
    { n: [4, 0], f: [-4, 0], bob: 0 }, { n: [2, 0], f: [-4, 1], bob: 1 }, { n: [0, 0], f: [0, 2], bob: 0 }, { n: [-2, 0], f: [3, 1], bob: -1 },
    { n: [-4, 0], f: [4, 0], bob: 0 }, { n: [-4, 1], f: [2, 0], bob: 1 }, { n: [0, 2], f: [0, 0], bob: 0 }, { n: [3, 1], f: [-2, 0], bob: -1 },
  ];
  // the body, row by row in her original coordinates: half width and how far forward it sits when she's side-on
  const BODY = {
    18: { k: 'neck', half: 1, fwd: 1 }, 19: { k: 'neck', half: 1.5, fwd: 1 }, 20: { k: 'shoulder', half: 5.5, fwd: 0 },
    21: { k: 'v', half: 4.5, fwd: .5 }, 22: { k: 'v', half: 4.5, fwd: 1 }, 23: { k: 'dress', half: 4.5, fwd: 2 }, 24: { k: 'dress', half: 4.5, fwd: 2 },
    25: { k: 'dress', half: 4, fwd: 1.5 }, 26: { k: 'ribbon', half: 4.5, fwd: 1 }, 27: { k: 'dress', half: 3.5, fwd: .5 }, 28: { k: 'dress', half: 3.5, fwd: .5 },
    29: { k: 'skirt', half: 4, fwd: .5 }, 30: { k: 'skirt', half: 4.5, fwd: .5 }, 31: { k: 'skirt', half: 5, fwd: .5 }, 32: { k: 'skirt', half: 5, fwd: .5 },
    33: { k: 'skirt', half: 5.5, fwd: .5 }, 34: { k: 'hem', half: 6, fwd: .5 },
  };

  // the front head, face included, comes straight from hestia.js so it stays the approved one
  const frontHead = face => Hestia.build(face).slice(2, 18).map(r => r.slice(10, 24));
  // pose: null | 'knock' (facing away, her right fist raised to a door; k 0 = drawn back, 1 = rapping)
  // reach: { near: [x, y], far: [x, y] } canvas spots her hands go to (elbows bend down); either may be left out
  // hair: how many pixels the tails trail by while she stands (they move as one mass); dip: 1 = she sinks a pixel
  // lean: pixels her head and shoulders go forward (or back, negative), bending from the hips; hands on a reach stay put
  // head: another view's head on this body, e.g. 'front' to look round at us
  function build(view, { step = null, face = 'open', sway = 0, dir = 1, pose = null, k = 0, head: headView = null, carry = false, reach = null, hair = 0, dip = 0, lean = 0 } = {}) {
    let handAt = null;
    const V = VIEW[view], t = V.turn, back = view === 'back';
    const cv = Array.from({ length: H }, () => Array(W).fill('.'));
    const set = (x, y, c) => { x = Math.round(x); y = Math.round(y); if (y >= 0 && y < H && x >= 0 && x < W) cv[y][x] = c; };
    const get = (x, y) => (cv[y] || [])[x] || '.';
    const wk = step === null ? { n: [1, 0], f: [-1, 0], bob: 0 } : WALK[step % 8];
    const bob = wk.bob + dip, Y = y => y + OY + bob;          // body rows bob; the feet stay on the ground
    const hs = 1 - .22 * t, cxAt = y => CX + (BODY[y] ? BODY[y].fwd : 0) * t * (back ? -1 : 1);
    // a part drawn with an ink edge wherever it crosses what's already there, so near limbs separate from the body
    const part = (pix) => {
      const mine = new Set(pix.map(([x, y]) => Math.round(x) + ',' + Math.round(y)));
      for (const [x, y, , noEdge] of pix) if (!noEdge) for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const X = Math.round(x) + dx, Y_ = Math.round(y) + dy;
        if (!mine.has(X + ',' + Y_) && get(X, Y_) !== '.' && get(X, Y_) !== 'O') set(X, Y_, 'O');
      }
      for (const [x, y, c] of pix) set(x, y, c);
    };
    // ---- tails: each a strip of hair hanging from its bow, trailing behind as she walks and swinging out of step
    const moving = step !== null;
    // Shorter than the front sprite's (they end at mid-thigh). Walking, each tail trails as one smooth curve that
    // only grows or eases by a pixel, a beat after her body bobs, so the hair moves as a mass: no row slips on its own.
    const LEN = 29;
    function tail(ax, which) {
      const pix = [], far = which === 'far';
      const beat = moving ? [3, 3, 4, 4, 3, 3, 4, 4][((step || 0) + (far ? 2 : 1)) % 8] : hair;
      for (let i = 0; i < LEN; i++) {
        const u = i / (LEN - 1);
        const w0 = i < 2 ? 4 : i < 5 ? 5 : i < LEN - 7 ? 6 : Math.max(2, 6 - Math.ceil((i - (LEN - 8)) * .6));
        const w = far && view === 'q3' ? Math.max(2, w0 - 2) : w0;
        const out = far ? 1 : -1;
        const spread = (i < 6 ? out * (i * .4) : out * 2.2) * (view === 'side' ? .2 : 1);
        const trail = -beat * Math.pow(u, 1.6);
        const s = i < 6 ? 0 : .8 * Math.sin((i - 6) / 6 + sway + (far ? 2.4 : 0));
        const x0 = Math.round(ax + spread + trail + s - w / 2), y = 6 + i + OY + bob;
        const split = i < 6 ? -1 : 3;
        for (let k = 0; k < w; k++) {
          const edge = k === 0 || k === w - 1, sheen = k === 1 && i > 1 && (i + (far ? 5 : 0)) % 13 < 10;
          pix.push([x0 + k, y, edge || (k === split && i < LEN - 6) ? 'j' : sheen ? 'H' : 'h']);
        }
      }
      return pix;
    }
    // ---- legs: hip to knee to foot, 2 px wide; the shoe points the way she faces
    function leg([dx, lift], near) {
      // seen from in front or behind, a step goes into depth: feet stay under the hips and the one further from us sits higher
      const deepLeg = view === 'front' || view === 'back';
      const hipX = deepLeg ? CX + (near ? -1.5 : 1) * hs : moving || view === 'side' ? CX + (near ? 0 : .5) * (moving ? 0 : 1) : CX + (near ? -1.5 : 1) * hs, hipY = 35 + OY + bob;
      const farther = deepLeg && (back ? dx > 1 : dx < -1);
      const fx = deepLeg ? hipX : hipX + dx * (.5 + .5 * t) * 1.1, fy = FOOT - 2 - lift - (farther ? 1 : 0);
      const kx = (hipX + fx) / 2 + (lift ? 1.5 : .5), ky = (hipY + fy) / 2;
      const pix = [];
      for (let y = hipY; y <= fy; y++) {
        const x = y < ky ? hipX + (kx - hipX) * (y - hipY) / (ky - hipY || 1) : kx + (fx - kx) * (y - ky) / (fy - ky || 1);
        pix.push([x, y, near ? 'f' : 'F'], [x + 1, y, 'F']);
      }
      const sx = Math.round(fx), sy = fy + 1;
      pix.push([sx, sy, 's'], [sx + 1, sy, 's'], [sx - (back ? 1 : 0), sy + 1, 's'], [sx + 1, sy + 1, 's'], [sx + 2 - (back ? 1 : 0), sy + 1, 's']);
      return pix;
    }
    // ---- arms: the shoulder never moves; the swing bends the arm below the band by whole pixels, so nothing shimmers.
    // In the views where a swing goes mostly towards or away from us (back), the hand only lifts a pixel.
    const ARM = [-2, -2, -1, 1, 2, 2, 1, -1];               // the near arm against the near leg (+ = forward); far arm opposite
    const SWING_X = { front: 0, q3: .6, side: 1, back: 0 };
    // Seen from in front or behind, a swing goes towards or away from us: the arm coming towards us is drawn over the
    // body and its hand pushes out a pixel; the one going away slips behind the body and looks shorter.
    const deep = SWING_X[view] === 0;
    const towards = level => back ? level < 0 : level > 0;
    function arm(level, near) {
      const shx = Math.round(view === 'side' ? CX + (near ? 0 : 1) : CX + (near ? -1 : 1) * 4.8 * hs + (near ? -.5 : 0)), shy = 21 + OY + bob;
      const out = near ? -1 : 1, a = Math.abs(level);
      const hold = carry && near && !deep;                 // carrying: the arm stays bent, the hand forward at her waist
      const dx = hold ? 3 : deep ? (towards(level) && a >= 2 ? out : 0) : Math.round(level * 1.5 * SWING_X[view]);
      const len = hold ? 9 : deep ? (towards(level) ? 12 : 12 - Math.round(a * 1.5)) : 12 - (a >= 2 ? 1 : 0);
      const pix = [];
      for (let r = 0; r <= len; r++) {
        const x = shx + (r < 4 ? 0 : Math.round(dx * (r - 3) / (len - 3))), y = shy + r, glove = r >= 7, band = r === 4;
        pix.push([x, y, band ? 'r' : glove ? 'g' : near ? 'f' : 'F', r < 4], [x + 1, y, band ? 'R' : glove ? 'G' : 'F', r < 4]);
      }
      // the hand: a rounded fist, its thumb towards where she faces when she's turned
      const hx = shx + dx, hy = shy + len;
      if (near) handAt = [hx + 1, hy];
      pix.push([hx, hy + 1, 'G'], [hx + 1, hy + 1, 'G']);
      if (!deep) pix.push([hx + 2, hy - 1, 'g'], [hx + 2, hy, 'G']);
      return pix;
    }
    // a bent limb along points, 2 px thick across its run; skin, the ribbon band, then glove from the elbow on
    function limb(pts, near) {
      const pix = []; let n = 0;
      for (let s_ = 0; s_ < pts.length - 1; s_++) {
        const [x0, y0] = pts[s_], [x1, y1] = pts[s_ + 1], steps = Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)), flat = Math.abs(x1 - x0) > Math.abs(y1 - y0);
        for (let i = 0; i <= steps; i++, n++) {
          const x = Math.round(x0 + (x1 - x0) * i / steps), y = Math.round(y0 + (y1 - y0) * i / steps);
          const c = s_ >= 1 ? 'g' : n === 4 ? 'r' : near ? 'f' : 'F', c2 = s_ >= 1 ? 'G' : n === 4 ? 'R' : 'F';
          pix.push([x, y, c, n < 3], flat ? [x, y + 1, c2, n < 3] : [x + 1, y, c2, n < 3]);
        }
      }
      const [fx, fy] = pts[pts.length - 1];
      pix.push([fx - 1, fy - 1, 'g'], [fx, fy - 1, 'g'], [fx + 1, fy - 1, 'G'], [fx - 1, fy, 'g'], [fx + 1, fy, 'G'], [fx, fy + 1, 'G']);
      return pix;
    }
    const knockArm = () => {                    // facing away: her right arm, on our right, bent up so the fist is at head height
      const sx = Math.round(CX + 4.8 * hs), sy = 21 + OY + bob;
      return limb([[sx, sy], [sx + 5, sy + 3], [sx + 6 + k, sy - 6 + k]], true);
    };
    // an arm to a given spot: two bones from the shoulder, the elbow hanging below the line between them
    const ARM_LEN = 11;
    function reachArm([hx, hy], near) {
      const sx = lean + (view === 'side' ? CX + (near ? 0 : 1) : Math.round(CX + (near ? -1 : 1) * 4.3 * hs)), sy = 21 + OY + bob;
      // never longer than her hanging arm (a hand too far off stops short); held closer, the arm foreshortens, so the elbow
      // only bends a little
      const d0 = Math.max(.01, Math.hypot(hx - sx, hy - sy)), d = Math.min(d0, ARM_LEN - .2);
      hx = Math.round(sx + (hx - sx) * d / d0); hy = Math.round(sy + (hy - sy) * d / d0);
      const dx = hx - sx, dy = hy - sy, len = Math.min(ARM_LEN, d * 1.15), A = len * .46, B = len - A, c = Math.min(d, len - .01);
      const along = (A * A - B * B + c * c) / (2 * c), off = Math.sqrt(Math.max(0, A * A - along * along));
      let nx = -dy / d, ny = dx / d; if (ny < 0) { nx = -nx; ny = -ny; }
      return limb([[sx, sy], [Math.round(sx + dx / d * along + nx * off), Math.round(sy + dy / d * along + ny * off)], [hx, hy]], true);
    }
    const nearSwing = moving ? ARM[step % 8] : 0, farSwing = -nearSwing;
    const behind = lv => deep && !towards(lv);
    // far side first
    if (BOWS[view].far || view === 'side') { const p = tail(V.tails.far, 'far'); if (view !== 'side' || moving) for (const [x, y, c] of p) set(x, y, c); }
    if (!(reach && reach.far) && view !== 'back' && !(deep && !behind(farSwing))) for (const [x, y, c] of arm(farSwing, false)) set(x, y, c);
    if (back && behind(farSwing) && pose !== 'knock') for (const [x, y, c] of arm(farSwing, false)) set(x, y, c);
    if (deep && behind(nearSwing)) for (const [x, y, c] of arm(nearSwing, true)) set(x, y, c);
    for (const [x, y, c] of leg(wk.f, false)) set(x, y, c);
    // body
    for (let y = 18; y <= 34; y++) {
      const b = BODY[y], cx = cxAt(y) + (b.k === 'hem' || b.k === 'skirt' ? (moving ? Math.round(-wk.n[0] * .15) : 0) : 0);
      const half = b.half * (b.k === 'neck' ? 1 : hs), x0 = Math.round(cx - half), x1 = Math.round(cx + half) - 1, yy = Y(y);
      const front = Math.round(cx + half * t * (back ? -1 : 1) * .6);           // where the front centre line falls
      for (let x = x0; x <= x1; x++) {
        let c;
        if (b.k === 'neck') c = y === 18 ? 'F' : 'f';
        else if (b.k === 'shoulder') c = 'f';
        else if (b.k === 'v') c = !back && Math.abs(x - front) < (y === 21 ? 1.5 : 1) ? 'f' : (x === x1 ? 'D' : 'd');
        else if (b.k === 'ribbon') c = x === x1 ? 'R' : 'r';
        else if (b.k === 'hem') c = (x + step) % 2 ? 'E' : 'D';
        else c = x === x1 || x === x1 - 1 && y > 30 ? 'D' : 'd';
        if (b.k === 'skirt' && !back && (x === front - 2 || x === front + 1) && y >= 30) c = 'D';
        set(x, yy, c);
      }
    }
    // ribbon knot at the front, halter straps
    if (!back) { set(cxAt(25) + 2 * t, Y(25), 'r'); set(cxAt(25) + 2 * t - 1, Y(25), 'r'); }
    // near leg over the skirt's shadow side
    part(leg(wk.n, true));
    // head
    const hv = headView || view, hy = 2 + OY + bob, head = hv === 'front' ? frontHead(face) : HEAD[hv];
    const bows = BOWS[hv], HX = V.hx;
    if (bows.far && hv === 'back') bows.far[2].forEach((r, dy) => [...r].forEach((c, dx) => c !== '.' && set(HX + bows.far[0] + dx, hy + bows.far[1] + dy, c)));
    head.forEach((row, dy) => [...row].forEach((c, dx) => { if (c !== '.') set(HX + dx, hy + dy, c); }));
    (FACES[hv][face] || FACES[hv].open).forEach(([x, y, s]) => [...s].forEach((c, i) => set(HX + x + i, hy + y, c)));
    if (bows.far && hv !== 'back') bows.far[2].forEach((r, dy) => [...r].forEach((c, dx) => c !== '.' && set(HX + bows.far[0] + dx, hy + bows.far[1] + dy, c)));
    // near tail, then the near bow over it, then the near arm in front of everything
    part(tail(V.tails.near, 'near'));
    bows.near[2].forEach((r, dy) => [...r].forEach((c, dx) => c !== '.' && set(HX + bows.near[0] + dx, hy + bows.near[1] + dy, c)));
    if (pose === 'knock') part(knockArm());
    else if (deep && !behind(farSwing)) part(arm(farSwing, false));
    if (lean) for (let y = 0; y < 35 + OY; y++) {
      const n = y < 23 + OY ? lean : Math.trunc(lean * (35 + OY - y) / 12), row = cv[y];
      cv[y] = row.map((_, x) => row[x - n] || '.');
    }
    if (reach && reach.far) part(reachArm(reach.far, false));
    if (reach && reach.near) part(reachArm(reach.near, true));
    else if (!(deep && behind(nearSwing))) part(arm(nearSwing, true));
    let rows = cv.map(r => r.join(''));
    if (dir < 0) rows = rows.map(r => [...r].reverse().join(''));
    rows.hand = handAt && (dir < 0 ? [W - 1 - handAt[0], handAt[1]] : handAt);   // where her near hand is, for things she holds
    return rows;
  }
  const TAU_ = Math.PI * 2;
  return { W, H, FOOT, OY, build, WALK };
})();
