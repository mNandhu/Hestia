// Hestia wordmark: hand-drawn pixel letters (variant A), sheared for the italic,
// with optional pixel-art treatments. Returns an SVG string.
//   wordmark(height, { shadow: 'dither'|'solid'|null, star: bool, starStyle: css, nodot: bool, glint: bool, bow: bool, fade: bool, animate: bool })
(function () {
  const G = {
    H: ['##..##', '##..##', '##..##', '######', '##..##', '##..##', '##..##'],
    e: ['......', '......', '.####.', '##..##', '######', '##....', '.####.'],
    s: ['......', '......', '.#####', '##....', '.####.', '....##', '#####.'],
    t: ['.##..', '.##..', '#####', '.##..', '.##..', '.##..', '..###'],
    i: ['##', '..', '##', '##', '##', '##', '##'],
    a: ['......', '......', '.####.', '....##', '.#####', '##..##', '.#####'],
  };
  const SLANT = 0.2, ROWS = 7;
  const BOW = ['##..##', '######', '##..##']; // sits on the i instead of its dot

  window.wordmark = function (height, o = {}) {
    const cells = []; // [x, y, letterIndex]
    let x = 0, iX = 0;
    [...'Hestia'].forEach((ch, k) => {
      const g = G[ch];
      g.forEach((row, y) => [...row].forEach((c, cx) => {
        if (c !== '#') return;
        if (ch === 'i' && y === 0 && (o.bow || o.star || o.nodot)) return; // replaced by the star, or taken away (nodot)
        cells.push([x + cx, y, k]);
      }));
      if (ch === 'i') iX = x;
      x += g[0].length + 1;
    });
    if (o.bow) BOW.forEach((row, y) => [...row].forEach((c, cx) => { if (c === '#') cells.push([iX - 2 + cx, y - 2, 4]); }));

    const width = x - 1, top = o.bow ? -2 : (o.star ? -2.7 : 0), shadowOff = o.shadow ? 1 : 0;
    const H = ROWS - top + shadowOff, W = width + H * SLANT + shadowOff;
    const id = 'w' + Math.random().toString(36).slice(2, 7);
    const occupied = new Set(cells.map(([cx, cy]) => cx + ',' + cy));
    const rect = (cx, cy, extra = '') => `<rect x="${cx}" y="${cy}" width="1" height="1"${extra}/>`;

    let defs = `<pattern id="${id}d" width="1" height="1" patternUnits="userSpaceOnUse"><rect width=".5" height=".5" style="fill:var(--wm-shadow, currentColor)"/><rect x=".5" y=".5" width=".5" height=".5" style="fill:var(--wm-shadow, currentColor)"/></pattern>`;
    let shadow = '';
    if (o.shadow) {
      // extrude down-right by 1 and 1.5 pixels; dithered (checkerboard) or solid
      const fill = o.shadow === 'dither' ? `url(#${id}d)` : 'currentColor';
      const op = o.shadow === 'dither' ? 'var(--wm-shadow-op, .55)' : '.2'; // a palette can colour the dither (--wm-shadow) and make it opaque
      shadow = `<g fill="${fill}" style="opacity:${op}">` + cells.filter(([cx, cy]) => !occupied.has((cx + 1) + ',' + (cy + 1)))
        .map(([cx, cy]) => `<rect x="${cx + 1}" y="${cy + 1}" width="1" height="1"/>`).join('') + '</g>';
    }
    // letters, grouped per letter so they can drop in on load
    const byLetter = {};
    cells.forEach(([cx, cy, k]) => (byLetter[k] = byLetter[k] || []).push(rect(cx, cy)));
    let letters = Object.entries(byLetter).map(([k, r]) => `<g class="wl" style="animation-delay:${k * 70}ms">${r.join('')}</g>`).join('');
    if (o.fade) {
      // bottom two rows dissolve into a dither
      defs += `<mask id="${id}m"><rect x="-5" y="${top - 1}" width="${W + 10}" height="${5 - top + 1}" fill="#fff"/><rect x="-5" y="5" width="${W + 10}" height="1" fill="url(#${id}m1)"/><rect x="-5" y="6" width="${W + 10}" height="1" fill="url(#${id}m2)"/></mask>
        <pattern id="${id}m1" width="1" height="1" patternUnits="userSpaceOnUse"><rect width="1" height="1" fill="#fff"/><rect x=".5" y=".5" width=".5" height=".5" fill="#000"/></pattern>
        <pattern id="${id}m2" width="1" height="1" patternUnits="userSpaceOnUse"><rect width=".5" height=".5" fill="#fff"/><rect x=".5" y=".5" width=".5" height=".5" fill="#fff"/></pattern>`;
      letters = `<g mask="url(#${id}m)">${letters}</g>`;
    }
    // star: a four-point sparkle in half-size pixels where the i's dot was; twinkles now and then
    let glint = '';
    if (o.star) {
      const star = ['...#...', '...#...', '..###..', '#######', '..###..', '...#...', '...#...'];
      const cx0 = iX + 1 - 1.75, cy0 = -0.9 - 1.75; // floats clear of the stem
      let r = '';
      star.forEach((row, y) => [...row].forEach((c, cx) => { if (c === '#') r += `<rect x="${cx0 + cx * .5}" y="${cy0 + y * .5}" width=".5" height=".5"/>`; }));
      glint = `<g class="wg" style="transform-origin:${iX + 1}px -.9px;${o.starStyle || ''}">${r}</g>`; // starStyle: e.g. hide it while it's being conjured
    }
    const sh = (H) * SLANT;
    return `<svg class="wm" viewBox="0 ${top} ${W} ${H}" height="${height * H / ROWS}" width="${height * W / ROWS}" aria-hidden="true">
      <defs>${defs}</defs>
      <g transform="matrix(1 0 ${-SLANT} 1 ${sh} 0)">${shadow}${letters}${glint}</g></svg>`;
  };

  // shared styles for the wordmark (injected once)
  const css = `
  .wm { display: block; overflow: visible; shape-rendering: crispEdges; fill: var(--wm-ink, currentColor); } /* --wm-ink: the letters' own colour, if the palette sets one */
  .wm-anim .wl { animation: wm-drop .3s cubic-bezier(.3, 1.6, .6, 1) both; }
  .wm .wg { animation: wm-twinkle 4s steps(1) infinite; }
  .wm-anim .wg { animation: wm-in .25s .6s steps(3) both, wm-twinkle 4s 1s steps(1) infinite; }
  .wm:hover .wg, a:hover .wm .wg { animation: wm-twinkle .5s steps(1) infinite; }
  @keyframes wm-drop { from { opacity: 0; transform: translateY(-3px); } }
  @keyframes wm-in { from { opacity: 0; transform: scale(.2); } }
  @keyframes wm-twinkle { 0%, 86%, 100% { opacity: 1; transform: scale(1); } 90% { opacity: .5; transform: scale(.6); } 94% { opacity: 1; transform: scale(1.25); } }
  @media (prefers-reduced-motion: reduce) { .wm * { animation: none !important; } }`;
  const st = document.createElement('style'); st.textContent = css; document.head.append(st);
})();
