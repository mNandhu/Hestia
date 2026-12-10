// Renders a scene of effects.html frame by frame and encodes a GIF with ffmpeg. Uses the e2e package's Playwright.
//   node docs/design/effects/capture.mjs <street|windup|conjure|dozing> <day|night> [ms per frame = 40] [t1,t2,... : PNGs only]
// Output: the GIF in docs/design/effects/gifs/; frames in docs/design/effects/out/ (gitignored).
import { createRequire } from 'node:module';
const require = createRequire(new URL('../../../packages/e2e/package.json', import.meta.url));
const { chromium } = require('@playwright/test');
import { mkdirSync, rmSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
const [scene, theme, step = '40', only] = process.argv.slice(2);
const dir = new URL('.', import.meta.url).pathname, out = dir + 'out/' + scene + '-' + theme;
rmSync(out, { recursive: true, force: true }); mkdirSync(out, { recursive: true }); mkdirSync(dir + 'gifs', { recursive: true });
const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 800, height: 600 } });
p.on('pageerror', e => console.error('PAGE', e.message));
await p.goto('file://' + dir + 'effects.html?scene=' + scene + '&theme=' + theme);
await p.waitForFunction(() => window.ready);
const P = await p.evaluate(() => window.P), st = await p.$('#stage'), dt = +step;
const times = only ? only.split(',').map(Number) : Array.from({ length: Math.round(P / dt) }, (_, i) => i * dt);
let i = 0;
for (const t of times) { await p.evaluate(t => window.render(t), t); await st.screenshot({ path: out + '/f' + String(i++).padStart(4, '0') + '.png' }); }
await b.close();
if (!only) execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-framerate', String(1000 / dt), '-i', out + '/f%04d.png', '-filter_complex', '[0]split[a][b];[a]palettegen=max_colors=256:reserve_transparent=0[p];[b][p]paletteuse=dither=bayer:bayer_scale=3', dir + 'gifs/' + scene + '-' + theme + '.gif']);
console.log(scene, theme, i, 'frames');
