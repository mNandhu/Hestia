// Hestia herself: the pixel mascot. One global, `Hestia`; the sprite sheet (hestia-sprites.html) and the
// prototype both load this file. Port it as a component.
//
//   Hestia.draw(rows, scale, y0, y1)            -> svg string of a character grid, auto-outlined
//   Hestia.peek(back, front, name, scale)        plays a status-line / empty-state peek (SEQ[name]) into two layers
//   Hestia.peekTop(scale)                        where to put those layers: px above the edge she peeks over
//   Hestia.conjure({ box, wm, card, her, fx })   the login lockup: she conjures the wordmark's star
//
// Built like the pixel-rpg rig: parts stamped onto a canvas (tails behind, then body, head, bows), each
// material in a few tones lit from the upper left, then one automatic 1-px outline around everything.
window.Hestia = (() => {
  const W = 34, H = 52;
  const blank = (n = H) => Array.from({ length: n }, () => Array(W).fill('.'));
  function stamp(cv, x0, y0, rows, mirror = true) {
    // rows are the left half; mirror fills the right half around the centre line (between cols 16 and 17)
    rows.forEach((row, dy) => [...row].forEach((c, dx) => {
      if (c === '.') return;
      const x = x0 + dx, y = y0 + dy;
      cv[y][x] = c;
      if (mirror) cv[y][W - 1 - x] = c;
    }));
  }
  function build(face = 'open', opts = {}) {
    const cv = blank();
    // Twin tails behind everything, drawn as two locks each: a dark parting line between them that wanders,
    // a gentle S-sway (one pixel), sheen on each lock in short runs, and tips that split at different lengths.
    // The two tails use different phases, so they don't mirror each other.
    for (const [side, phase] of [[0, (opts.sway || 0)], [1, 2.4 + (opts.sway || 0)]]) {
      for (let i = 0; i < 41; i++) {
        const x0 = (i < 4 ? 5 - i : 1) + (i < 6 ? 0 : Math.round(0.9 * Math.sin((i - 6) / 5 + phase)));
        const w = i < 2 ? 4 : i < 5 ? 5 : 6;
        const split = i < 6 ? -1 : 3 + Math.round(0.6 * Math.sin(i / 4 + phase));
        const outer = i < 28 ? split : Math.max(0, split - Math.floor((i - 28) / 2));       // outer lock ends first
        const inner = i < 28 ? w - split - 1 : Math.max(0, w - split - 1 - Math.floor((i - 28) / 3));
        const put = (k, c) => { const X = x0 + k, Y = 6 + i; cv[Y][side ? W - 1 - X : X] = c; };
        if (split < 0) { for (let k = 0; k < w; k++) put(k, k === 0 || k === w - 1 ? 'j' : (k === 1 ? 'H' : 'h')); continue; }
        for (let k = 0; k < outer; k++) put(k, k === 0 ? 'j' : (k === 1 && (i + 2) % 9 < 5) ? 'H' : 'h');
        if (i < 28 || inner > 0) put(split, 'j');
        for (let k = 0; k < inner; k++) put(split + 1 + k, k === inner - 1 ? 'j' : (k === 0 && i % 9 < 5) ? 'H' : 'h');
      }
    }
    // body, left half from x=9 (f/F skin, d/D dress, r ribbon, g/G gloves, s shoes).
    // Halter dress with a V neckline; bust, ribbon under it, narrow waist, skirt over the hips.
    // A one-pixel gap between arm and body lets the outline separate them.
    stamp(cv, 9, 18, [
      '.......F',
      '....ffff',
      '.fffffff',
      'ff.ddddf',
      'ff.ddddd',
      'fF.ddddd',
      'fF.Ddddd',
      'fF.dDDdd',
      'rrrrrrrr',
      'fF...ddd',
      'gG...ddd',
      'gG..Dddd',
      'gG.Ddddd',
      'gg.Ddddd',
      '...Ddddd',
      '..DDdddd',
      '..DDDDDD',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....fF.',
      '.....ss.',
      '....sss.',
    ]);
    // head, 14 wide, left half from x=10
    stamp(cv, 10, 2, [
      '....jjj',
      '..jjhhh',
      '.jhhHHH',
      'jhHHhhh',
      'jhhhhhh',
      'jhhhhhh',
      'jhhfhhh',
      'jhffhhh',
      'jhfffff',
      'jhfffff', 'jhfffff', 'jhfffff', 'jhfffff', // eye rows, drawn below
      '.hfffff',
      '..jffff',
      '...jFFF',
    ]);
    // bows where the tails are tied (t white, r blue knot)
    stamp(cv, 6, 3, ['tt.', 'trt', 'tt.']);
    const set = (x, y, c) => { cv[y][x] = c; };
    const line = (x, y, str) => [...str].forEach((c, i) => c !== ' ' && set(x + i, y, c));
    FACE[face](set, line);
    // Dress details. Halter straps up to the neck.
    set(15, 19, 'D'); set(18, 19, 'D'); set(14, 20, 'D'); set(19, 20, 'D');
    // The ribbon: wraps each upper arm, runs under the bust and lifts between.
    line(12, 26, 'rrrr'); line(16, 26, 'dd'); line(16, 25, 'rr'); line(18, 26, 'rrrr');
    line(14, 27, 'R'); line(19, 27, 'R');                          // its shadow at the sides of the waist
    line(9, 25, 'rr'); line(23, 25, 'rr');                         // bands round her upper arms
    // skirt: two pleats, a deeper fold in the middle, a lace-like hem
    for (let y = 30; y <= 33; y++) { set(14, y, 'D'); set(19, y, 'D'); }
    set(16, 32, 'E'); set(17, 33, 'E'); set(16, 33, 'D');
    for (let x = 11; x <= 22; x++) set(x, 34, x % 2 ? 'E' : 'D');
    // glove cuffs, shoe straps
    line(9, 28, 'DD'); line(23, 28, 'DD');
    line(14, 44, 'rr'); line(18, 44, 'rr');
    return cv.map(r => r.join(''));
  }
  // Faces. Eyes sit at x 12-14 and 19-21, rows 11-14; mouth around row 16.
  const FACE = {
    smile(set, line) { // happy closed eyes, a soft smile
      for (const x of [12, 19]) { set(x + 1, 12, 'e'); set(x, 13, 'e'); set(x + 2, 13, 'e'); }
      set(12, 15, 'p'); set(21, 15, 'p'); line(16, 16, 'mm');
    },
    open(set, line) { // 2 wide and taller: lash line and three iris rows
      for (const x of [13, 19]) { line(x, 11, 'ee'); line(x, 12, 'wb'); line(x, 13, 'bB'); line(x, 14, 'cb'); }
      set(12, 15, 'p'); set(21, 15, 'p'); line(16, 16, 'mm');
    },
    closed(set, line) { // asleep: lids down, mouth a little open
      for (const x of [13, 19]) line(x, 14, 'ee');
      set(12, 15, 'p'); set(21, 15, 'p'); set(16, 16, 'm');
    },
    surprised(set, line) { // eyes wide, small pupils, mouth open
      for (const x of [13, 19]) { line(x, 11, 'ee'); line(x, 12, 'wc'); line(x, 13, 'cB'); line(x, 14, 'cc'); }
      line(16, 16, 'nn'); line(16, 17, 'nn');
    },
    up(set, line) { // looking up: pupils at the top of the eye
      for (const x of [13, 19]) { line(x, 11, 'ee'); line(x, 12, 'Bb'); line(x, 13, 'wb'); line(x, 14, 'cc'); }
      set(12, 15, 'p'); set(21, 15, 'p'); line(16, 16, 'mm');
    },
    side(set, line) { for (const x of [13, 19]) { line(x, 11, 'ee'); line(x, 12, 'bw'); line(x, 13, 'bB'); line(x, 14, 'cB'); } set(12, 15, 'p'); set(21, 15, 'p'); line(17, 16, 'mm'); },
    sideL(set, line) { for (const x of [13, 19]) { line(x, 11, 'ee'); line(x, 12, 'wb'); line(x, 13, 'Bb'); line(x, 14, 'Bc'); } set(12, 15, 'p'); set(21, 15, 'p'); line(15, 16, 'mm'); },
    blink(set, line) { for (const x of [13, 19]) line(x, 13, 'ee'); set(12, 15, 'p'); set(21, 15, 'p'); line(16, 16, 'mm'); },
  };
  const PAL = { j: '#1a1c2e', h: '#2f3658', H: '#566aa8', f: '#fde6d6', F: '#eebca5', e: '#121212', w: '#ffffff', b: '#3d86f0', B: '#1d4fb8', c: '#8cc4ff', C: '#5aa2f0',
    p: '#f6c9c0', n: '#b5524c', m: '#c47069', d: '#ffffff', D: '#d4d8e4', E: '#b3bbd1', R: '#2350a8', r: '#3d7be0', t: '#ffffff', g: '#ffffff', G: '#d4d8e4', s: '#ffffff',
    S: '#e8a317', Y: '#ffd866', z: '#6f6e69', x: '#d4372c', O: '#121212' };
  const NO_EDGE = 'zx'; // floating marks get no outline
  const HAIR = 'jhH';
  function draw(rows, scale, y0 = 0, y1 = H) {
    // automatic outline: any empty cell touching the figure (4-neighbour) becomes ink. The outline on the outer
    // side of her hair takes --rim, so a dark page can light the edges of the navy tails (unset: plain outline).
    const at = (x, y) => (rows[y] || '')[x] || '.';
    const solid = (x, y) => { const c = at(x, y); return c !== '.' && !NO_EDGE.includes(c); };
    const w = rows[0].length;
    let r = '';
    const px = (x, y, fill) => { r += `<rect x="${x}" y="${y - y0}" width="1" height="1" ${fill}/>`; };
    for (let y = y0; y < y1; y++) for (let x = 0; x < w; x++) {
      const c = at(x, y);
      if (c !== '.') px(x, y, `fill="${PAL[c]}"`);
      else if ([[1, 0], [-1, 0], [0, 1], [0, -1]].some(([dx, dy]) => solid(x + dx, y + dy)))
        px(x, y, HAIR.includes(at(x < w / 2 ? x + 1 : x - 1, y)) ? `style="fill:var(--rim, ${PAL.O})"` : `fill="${PAL.O}"`);
    }
    return `<svg viewBox="0 0 ${w} ${y1 - y0}" width="${w * scale}" height="${(y1 - y0) * scale}" shape-rendering="crispEdges" style="display:block">${r}</svg>`;
  }

  // read as each animation starts, so a change while the page is open applies to the next one (the app restarts them)
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  // Plays frames into a set of layer elements: each frame is { ms, html: [one per layer], run? }. Looping, or once
  // and hold the last frame; then: what to play after a one-shot ends. Stops by itself once the layers leave the page;
  // pauses while they're hidden (display: none, here or above) and resumes when they show. stop(els) ends it.
  // Under reduced motion only the frame shown runs its `run`, so each `run` must set the whole state it touches.
  function play(els, frames, loop, then) {
    const reduce = motion.matches;
    let i = reduce ? (loop ? 0 : frames.length - 1) : 0;
    stop(els);
    const step = () => {
      if (!els[0].isConnected) return;
      if (!els[0].getClientRects().length) { els[0]._t = setTimeout(step, 250); return; }
      const f = frames[i];
      (f.html || []).forEach((h, k) => { if (els[k]._h !== h) { els[k].innerHTML = h; els[k]._h = h; } });
      if (f.run) f.run();
      if (!loop && i === frames.length - 1 && then) { els[0]._t = setTimeout(then, reduce ? 0 : f.ms); return; }
      if (reduce || (!loop && i === frames.length - 1)) return;
      i = (i + 1) % frames.length; els[0]._t = setTimeout(step, f.ms);
    };
    step();
  }
  const stop = els => clearTimeout(els[0]._t);

  // ---------------- peeking ----------------
  // Two layers: head and shoulders behind the edge, hands in front of it so the fingers curl over.
  // PAD rows of headroom above the canvas hold the z's, the "!" and the like.
  const PAD = 10, EDGE = 19;
  const HANDS = {
    grip: [[9, 16, ['.gg.', 'gggG', 'gGgG', 'G.G.']], [20, 16, ['.gg.', 'Gggg', 'GgGg', '.G.G']]],
    chin: [[8, 17, ['.gggggggggggggggg', 'gGgggggGGgggggGgg', 'GGGGGGGGGGGGGGGGG']]],
  };
  const Z = { s: ['zzz', '.z.', 'zzz'], m: ['zzzz', '..z.', '.z..', 'zzzz'], l: ['zzzzz', '...z.', '..z..', '.z...', 'zzzzz'] };
  const ZM = { s: [24, 0, Z.s], m: [27, -4, Z.m], l: [29, -10, Z.l] };
  const BANG = [30, -7, ['xx', 'xx', 'xx', '..', 'xx']];
  // an anime sweat drop: a teardrop with a white glint, on the side of her head
  const sweat = k => [23, 6 + k, ['.c.', '.c.', 'cwc', 'cwC', 'cCC', '.C.']];
  const stampPat = (cv, [x, y, pat]) => pat.forEach((row, dy) => [...row].forEach((c, dx) => { const Y = PAD + y + dy; if (c !== '.' && cv[Y]) cv[Y][x + dx] = c; }));
  function peekFrame({ face, hands = 'grip', drop = 0, sway = 0, marks = [] }) {
    const back = blank(PAD + H), front = blank(PAD + H);
    build(face, { sway }).forEach((r, y) => [...r].forEach((c, x) => { const Y = PAD + y + drop; if (c !== '.' && back[Y]) back[Y][x] = c; }));
    HANDS[hands].forEach(p => stampPat(front, p));
    marks.forEach(m => stampPat(back, m));
    return { back: back.map(r => r.join('')), front: front.map(r => r.join('')) };
  }
  const SEQ = {
    quiet: { loop: true, note: 'Services up, Hestia has nothing to do. Breathing: her head bobs a pixel; now and then she opens her eyes.',
      frames: [{ f: { face: 'smile' }, ms: 900 }, { f: { face: 'smile', drop: 1 }, ms: 900 }, { f: { face: 'smile' }, ms: 900 }, { f: { face: 'smile', drop: 1 }, ms: 900 },
               { f: { face: 'open' }, ms: 1400 }, { f: { face: 'blink' }, ms: 120 }] },
    busy: { loop: true, note: 'Waking or stopping something, or requests queued. Eyes darting, a sweat drop running down.',
      frames: [{ f: { face: 'open', marks: [sweat(0)] }, ms: 380 }, { f: { face: 'side', marks: [sweat(1)] }, ms: 380 },
               { f: { face: 'sideL', marks: [sweat(2)] }, ms: 380 }, { f: { face: 'blink' }, ms: 140 }] },
    dozing: { loop: true, note: 'Everything asleep. Chin on her arms, zzz.',
      frames: [[], ['s'], ['s', 'm'], ['s', 'm', 'l'], ['m', 'l'], ['l']].map(zs => ({ f: { face: 'closed', hands: 'chin', drop: 2, marks: zs.map(z => ZM[z]) }, ms: 520 })) },
    alarmed: { loop: false, note: 'Something failed. Plays once: she jolts up, then stays alarmed.',
      frames: [{ f: { face: 'smile' }, ms: 900 }, { f: { face: 'surprised', drop: -3, marks: [BANG] }, ms: 110 },
               { f: { face: 'surprised', drop: -1, marks: [BANG, sweat(0)] }, ms: 110 }, { f: { face: 'surprised', marks: [BANG, sweat(0)] }, ms: 0 }] },
    curious: { loop: true, note: 'Empty states, and the connection dropping: looking around at what is (not) there.',
      frames: [{ f: { face: 'side' }, ms: 1600 }, { f: { face: 'blink' }, ms: 120 }, { f: { face: 'sideL' }, ms: 1400 }, { f: { face: 'open' }, ms: 900 }] },
  };
  const peekFrames = (name, scale) => SEQ[name].frames.map(({ f, ms }) => {
    const fr = peekFrame(f);
    return { ms, html: [draw(fr.back, scale, 0, PAD + EDGE + 3), draw(fr.front, scale, 0, PAD + EDGE + 3)] };
  });
  const peekTop = scale => -(PAD + EDGE) * scale;
  const peek = (back, front, name, scale = 2) => play([back, front], peekFrames(name, scale), SEQ[name].loop);

  // ---------------- login: she conjures the i's dot ----------------
  // Waist-up behind the sign-in card's top-left corner, clear of the letters. She cups a light at her chest,
  // raises her hand, and a gold trail arcs over the word to the i, where it becomes the wordmark's star (gold for a
  // beat, then the letters' colour). Plays once, then idles: she blinks now and then, the star twinkles as usual.
  const CUT = 30; // the card's top edge crosses her here, below the waist ribbon
  function castFrame(pose, face, opts = {}) { // pose: 'gather' | 'glow' | 'raise' | 'cast' | 'rest'
    const cv = build(face, opts).map(r => [...r]);
    const clear = xs => { for (let y = 21; y <= 31; y++) for (const x of xs) if ('fFgGrRD'.includes(cv[y][x])) cv[y][x] = '.'; };
    clear([8, 9, 10, 11]); if (pose !== 'rest') clear([22, 23, 24, 25]);
    const put = (x, y, str) => [...str].forEach((c, i) => { if (c !== '.' && cv[y] && x + i >= 0 && x + i < W) cv[y][x + i] = c; });
    const cells = list => list.forEach(([y, x, t]) => put(x, y, t));
    if (pose === 'gather' || pose === 'glow') { // both hands cupped at her chest round a little light
      cells([[21, 9, 'fF'], [22, 9, 'fF'], [23, 10, 'fF'], [24, 11, 'fff'], [25, 11, 'FFF'], [23, 14, 'gG'], [24, 14, 'gG'], [25, 14, 'gG']]);
      cells([[21, 23, 'Ff'], [22, 23, 'Ff'], [23, 22, 'Ff'], [24, 20, 'fff'], [25, 20, 'FFF'], [23, 18, 'Gg'], [24, 18, 'Gg'], [25, 18, 'Gg']]);
      cells([[23, 16, 'YY'], [24, 16, 'SS']]);
      if (pose === 'glow') cells([[19, 16, 'YY'], [20, 15, 'YSSY'], [21, 16, 'YY']]);
    } else // her right hand (viewer's left) rests at her waist
      cells([[21, 9, 'fF'], [22, 9, 'fF'], [23, 9, 'rr'], [24, 9, 'fF'], [25, 9, 'fF'], [26, 9, 'fffff'], [27, 10, 'FFFF'], [25, 14, 'gG'], [26, 14, 'gG'], [27, 14, 'gG']]);
    if (pose === 'raise') // halfway: elbow out, forearm up, the light in her palm
      cells([[21, 23, 'fff'], [22, 23, 'FFF'], [21, 26, 'r'], [22, 26, 'r'], [20, 27, 'fF'], [19, 27, 'fF'], [18, 27, 'fF'], [17, 27, 'fF'], [16, 27, 'gG'], [15, 27, 'gG'], [14, 27, 'g.g'], [12, 27, 'YY'], [13, 27, 'SS']]);
    if (pose === 'cast') // up and out towards the word, fingers open
      cells([[20, 23, 'fF'], [19, 24, 'fF'], [18, 24, 'rr'], [17, 25, 'fF'], [16, 25, 'fF'], [15, 26, 'fF'], [14, 26, 'fF'], [13, 27, 'fF'], [12, 27, 'fF'],
             [11, 27, 'gG'], [10, 27, 'ggG'], [9, 27, 'g.g']]);
    return cv.map(r => r.join(''));
  }
  // little gold sparkles, drawn in screen pixels (px per pixel) on their own layer
  const SPARK = { l: ['...Y...', '...S...', '..YSY..', 'YSSwSSY', '..YSY..', '...S...', '...Y...'], m: ['..Y..', '..S..', 'YSwSY', '..S..', '..Y..'], s: ['.Y.', 'YSY', '.Y.'] };
  const sparkSvg = (parts, px) => `<svg width="1" height="1" style="position:absolute;left:0;top:0;overflow:visible" shape-rendering="crispEdges">${parts.map(([kind, cx, cy]) => {
    const g = SPARK[kind], o = (g.length - 1) / 2, X = Math.round(cx / px) * px, Y = Math.round(cy / px) * px;
    return g.flatMap((row, y) => [...row].map((c, x) => c === '.' ? '' : `<rect x="${X + (x - o) * px}" y="${Y + (y - o) * px}" width="${px}" height="${px}" fill="${PAL[c]}"/>`)).join('');
  }).join('')}</svg>`;
  // box: a positioned container holding the rest. wm: holds the wordmark svg (the star variant). card: what she
  // stands behind. her, fx: empty absolutely-positioned layers in box (her under the card, fx above everything).
  // Measures the page, so call it once they are laid out (fonts loaded); call it again to replay. If the layout
  // changes, call it with settled: true to re-measure and go straight to the idle (star in place).
  function conjure({ box, wm, card, her, fx }, { scale = 2, inset = 14, settled = false } = {}) {
    const o = box.getBoundingClientRect(), k = o.width / box.offsetWidth || 1; // k: in case a CSS transform scales the box
    const rel = el => { const r = el.getBoundingClientRect(); return { x: (r.left - o.left) / k, y: (r.top - o.top) / k, w: r.width / k, h: r.height / k }; };
    const c = rel(card), g = wm.querySelector('.wg'), s = rel(g);
    const SL = c.x + inset, ST = c.y - CUT * scale;
    Object.assign(her.style, { left: SL + 'px', top: ST + 'px' });
    const star = [s.x + s.w / 2, s.y + s.h / 2];
    const from = [SL + 29 * scale, ST + 6 * scale]; // just above her open fingers
    const ctrl = [from[0] + (star[0] - from[0]) * 0.35, Math.min(from[1], star[1]) - 46];
    const bez = t => [0, 1].map(i => (1 - t) ** 2 * from[i] + 2 * (1 - t) * t * ctrl[i] + t * t * star[i]);
    // the star's look per frame: set property by property, so its transform-origin stays
    const look = (opacity = '', transform = '', fill = '', animation = opacity || transform || fill ? 'none' : '') =>
      () => Object.assign(g.style, { opacity, transform, fill, animation });
    const HIDE = look('0'), GOLD = '#e8a317';
    const F = (ms, pose, face, parts, star = HIDE) => ({ ms, html: [draw(castFrame(pose, face), scale, 0, CUT + 2), sparkSvg(parts, scale)], run: star });
    const trail = [0.12, 0.27, 0.42, 0.57, 0.72, 0.87].map(t => F(80, 'cast', 'up', [['s', ...bez(Math.max(0, t - 0.16))], ['m', ...bez(Math.max(0, t - 0.08))], ['l', ...bez(t)]]));
    const burst = r => [[-r, -r], [r, -r], [-r, r], [r, r]].map(([dx, dy]) => ['s', star[0] + dx, star[1] + dy]);
    const rest = look();
    const intro = [
      F(800, 'gather', 'blink', []), F(260, 'glow', 'blink', []), F(150, 'raise', 'up', []), F(140, 'cast', 'up', [['l', ...from]]),
      ...trail,
      F(80, 'cast', 'up', burst(8), look('', 'scale(.45)', GOLD)), F(90, 'cast', 'up', burst(14), look('', 'scale(1.25)', GOLD)),
      F(160, 'cast', 'smile', [], look('', '', GOLD)), F(340, 'cast', 'smile', [], rest), F(1600, 'rest', 'smile', [], rest),
    ];
    const idle = [F(2600, 'rest', 'open', [], rest), F(120, 'rest', 'blink', [], rest), F(3200, 'rest', 'open', [], rest), F(1400, 'rest', 'smile', [], rest)];
    const els = [her, fx];
    if (settled) play(els, idle, true);
    else play(els, intro, false, () => play(els, idle, true));
  }

  return { W, H, PAD, EDGE, CUT, PAL, FACE, SEQ, build, draw, play, stop, peekFrame, peekFrames, peekTop, peek, castFrame, sparkSvg, conjure };
})();
