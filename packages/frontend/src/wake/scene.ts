// The starting-up page's picture, on one canvas in sprite pixels: Hestia at a workbench winding the key of a little
// machine (the service), and the service's name under it, which is the loader. Drawn imperatively; Wake.tsx says what
// is going on through `look()`. Prototype and notes: docs/design/effects on branch design/effects (scene `windup`).
import { PAL } from '../pixel/hestia'
import { build, OY, type Face } from '../pixel/walker'
import { layoutName } from './nameLayout'

export type Phase =
  /** Looking, or letting it settle: nothing to wind yet. */
  | 'wait'
  | 'wind'
  | 'ready'
  | 'fail'
/** `progress`: 0..1 against the usual start, null when there's nothing to measure against. */
export type Look = { phase: Phase; progress: number | null }

type Point = [number, number]
type Palette = Record<'ink' | 'dim' | 'O' | 'body' | 'shade' | 'top' | 'topShade' | 'screen' | 'face' | 'faceDim' | 'off' | 'amber' | 'green' | 'red' | 'lit' | 'metal' | 'metalHi' | 'tick' | 'rim', string>
const DAY: Palette = {
  ink: '#1a1c2e', dim: '#cdd0d8', O: '#1a1c2e', body: '#ffffff', shade: '#d4d8e4', top: '#ffffff', topShade: '#d4d8e4', screen: '#1a1c2e', face: '#8cc4ff',
  faceDim: '#3b4570', off: '#cdd0d8', amber: '#e8a317', green: '#18a058', red: '#d4372c', lit: '#fff1b8', metal: '#a4a8b5', metalHi: '#ffffff', tick: '#666a79', rim: '#121212',
}
const NIGHT: Palette = {
  ink: '#ecedf0', dim: '#3a3d44', O: '#55596a', body: '#c9ccd6', shade: '#a4a8b5', top: '#3a3d44', topShade: '#2a2c31', screen: '#1a1c2e', face: '#8cc4ff',
  faceDim: '#3b4570', off: '#3a3d44', amber: '#f0a92a', green: '#3ccf7d', red: '#f2615a', lit: '#fff6d0', metal: '#a4a8b5', metalHi: '#ecedf0', tick: '#8d909c', rim: '#566aa8',
}

const BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]].map(r => r.map(v => (v + 0.5) / 16))
const clamp = (v: number) => Math.min(1, Math.max(0, v))

// One turn of the key in eighths, her hand starting at the top: a beat held, the push down fast, the way back up
// slower. She goes with it: up and back before the push, her weight over the key at the bottom, where it clicks.
const HOLD = [170, 60, 50, 50, 130, 120, 110, 110]
const LEAN = [-1, 0, 1, 2, 2, 2, 1, 0]
const DIP = [-1, -1, 0, 1, 1, 1, 0, 0]
const TURN = 800, PUSH = 330
const LAMPS = 6
// grid rows: the bench's top edge and, under it, the name
const BENCH = 46, NAME = BENCH + 14
// the bench cuts her off below the waist; the machine; the key's axis and reach (from her canvas's left and top)
const CUT = 30 + OY, HER_TOP = BENCH - CUT
const MACHINE = { w: 28, h: 22, dx: 45 }
const AXIS = { x: 34, y: 29, reach: 5 }
const GROUP = 80 // her and the machine together, for centring
const FRAME = 40
const FRONT = 0.22 // how wide the dithered edge of the ink is, as a share of the name
const SETTLED = 60_000 // reduced motion: a still from well after each change

const WING = ['..OOO..', '.OHHmO.', 'OHOOOmO', 'OmO.OmO', 'OmOOOmO', '.OmmmO.', '..OOO..']
const EDGE_ON = ['.OOOOO.', 'OHHmmmO', '.OOOOO.']
const FIST = ['.OOO.', 'OwwwO', 'wwwsO', 'OwssO', '.OOO.']
const ZED = { s: ['zzz', '.z.', 'zzz'], m: ['zzzz', '..z.', '.z..', 'zzzz'] }
const BANG = ['xx', 'xx', 'xx', '..', 'xx']
const SWEAT = ['.c.', '.c.', 'cwc', 'cwC', 'cCC', '.C.']

/** Plays the scene into `canvas`, as wide as its parent, until the returned function is called. `still`: no motion
 * (the picture still follows what `look` says). */
export function playScene(canvas: HTMLCanvasElement, id: string, look: () => Look, still: boolean): () => void {
  const ctx = canvas.getContext('2d')
  const box = canvas.parentElement
  if (!ctx || !box) return () => {}
  let gridW = 0
  let name = layoutName(id, 160)
  let C = DAY

  const fit = () => {
    const width = box.clientWidth
    if (!width) return
    const scale = width < 520 ? 3 : 4
    gridW = Math.floor(width / scale)
    name = layoutName(id, gridW)
    canvas.width = gridW
    canvas.height = NAME + name.lines.length * 11 * name.z
    canvas.style.width = `${canvas.width * scale}px`
    canvas.style.height = `${canvas.height * scale}px`
    last = -1
  }

  /** One pixel; `a` < 1 dithers it. */
  const put = (x: number, y: number, c: string, a = 1) => {
    x = Math.round(x)
    y = Math.round(y)
    if (a < 1 && a <= BAYER[y & 3][x & 3]) return
    ctx.fillStyle = c
    ctx.fillRect(x, y, 1, 1)
  }
  const blit = (x: number, y: number, rows: string[], map: Record<string, string>) =>
    rows.forEach((r, dy) => [...r].forEach((c, dx) => map[c] && put(x + dx, y + dy, map[c])))

  // her rows, with the automatic outline hestia.js gives her (her hair's outer side takes the rim colour)
  const drawHer = (x0: number, y0: number, rows: string[]) => {
    const at = (x: number, y: number) => rows[y]?.[x] ?? '.'
    for (let y = 0; y < CUT; y++)
      for (let x = 0; x < rows[0].length; x++) {
        const c = at(x, y)
        if (c !== '.') put(x0 + x, y0 + y, PAL[c])
        else if (at(x + 1, y) !== '.' || at(x - 1, y) !== '.' || at(x, y + 1) !== '.' || at(x, y - 1) !== '.')
          put(x0 + x, y0 + y, 'jhH'.includes(at(x < rows[0].length / 2 ? x + 1 : x - 1, y)) ? C.rim : PAL.O)
      }
  }

  const drawBench = (mx: number) => {
    for (let x = 0; x < gridW; x++) {
      const a = clamp((Math.min(x, gridW - 1 - x) - 2) / 26) // both ends break up into the page
      const under = x > mx + 1 && x < mx + MACHINE.w + 1
      put(x, BENCH, C.O, a)
      put(x, BENCH + 1, under ? C.topShade : C.top, a)
      put(x, BENCH + 2, under && x % 2 ? C.topShade : C.top, a)
      put(x, BENCH + 3, C.O, a)
      for (let r = 0; r < 6; r++) put(x, BENCH + 4 + r, C.topShade, a * (0.55 - r * 0.1))
    }
  }

  type Eye = 'shut' | 'open' | 'happy' | 'cross'
  const drawMachine = (x0: number, y0: number, m: { ball: string; lamps: string[]; eyes: [Eye, Eye]; face: string }) => {
    const { w, h } = MACHINE
    for (let y = 0; y < h; y++)
      for (let x = 0; x < w; x++) {
        const sideEdge = x === 0 || x === w - 1, edge = sideEdge || y === 0 || y === h - 1
        if (sideEdge && (y === 0 || y === h - 1)) continue
        put(x0 + x, y0 + y, edge ? C.O : x === w - 2 || y === h - 2 ? C.shade : C.body)
      }
    put(x0 + 14, y0 - 1, C.O)
    put(x0 + 14, y0 - 2, C.O)
    blit(x0 + 12, y0 - 6, ['.OOO.', 'OaaaO', 'OaaaO', '.OOO.'], { O: C.O, a: m.ball })
    for (let y = 3; y <= 11; y++) for (let x = 4; x <= w - 5; x++) put(x0 + x, y0 + y, y === 3 || y === 11 || x === 4 || x === w - 5 ? C.O : C.screen)
    const f = (x: number, y: number) => put(x0 + 4 + x, y0 + 3 + y, m.face)
    const EYES: Record<Eye, Point[]> = {
      shut: [[0, 4], [1, 4]],
      open: [[0, 3], [1, 3], [0, 4], [1, 4]],
      happy: [[-1, 4], [0, 3], [1, 3], [2, 4]],
      cross: [[-1, 2], [1, 2], [0, 3], [-1, 4], [1, 4]],
    }
    m.eyes.forEach((e, i) => EYES[e].forEach(([x, y]) => f((i ? 13 : 5) + x, y)))
    f(9, 6)
    if (m.eyes[0] === 'happy' || m.eyes[0] === 'cross') f(10, 6)
    m.lamps.forEach((c, i) => blit(x0 + 5 + Math.floor(i * 3.4), y0 + 15, ['aa', 'aa'], { a: c }))
  }

  const drawKey = (kx: number, ky: number, wing: number, to: number) => {
    const K = { O: C.O, m: C.metal, H: C.metalHi }
    for (let x = kx + 2; x < to; x++) blit(x, ky - 1, ['O', 'm', 'O'], K)
    if (Math.abs(wing) < 2) return blit(kx - 1, ky - 1, EDGE_ON, K)
    blit(kx + 1, ky - 1, ['OOO', 'mmm', 'OOO'], K)
    for (const w of [-wing, wing]) blit(kx - 1, ky + w - 3, WING, K)
  }

  const burst = (x: number, y: number, r: number) => {
    for (const a of [-2.4, -1.57, -0.7, -3.3, 0.1]) for (let s = 0; s < 2; s++) put(x + Math.cos(a) * (r + s), y + Math.sin(a) * (r + s), C.tick)
  }

  // The name: asleep it's grey, ink soaks through it from the left as the service wakes, its front a dither.
  // `ink(u)`: how much of it has reached `u` (0..1 along the name). `lift(k)`: where letter k sits, in grid pixels.
  const drawName = (ink: (u: number) => number, color: string, lift: (k: number) => number) => {
    const total = name.lines.reduce((n, l) => n + l.w, 0)
    let before = 0, letters = 0
    name.lines.forEach((line, row) => {
      const x0 = Math.round((gridW - line.w * name.z) / 2), y0 = NAME + row * 11 * name.z
      let max = 0
      for (const [x, y, k] of line.cells) {
        max = Math.max(max, k)
        const dy = lift(letters + k)
        for (let i = 0; i < name.z; i++)
          for (let j = 0; j < name.z; j++) {
            const X = x0 + x * name.z + i, Y = y0 + y * name.z + j + dy
            put(X, Y, C.dim)
            put(X, Y, color, ink((before + x + i / name.z) / total))
          }
      }
      before += line.w
      letters += max + 1
    })
  }
  const soak = (p: number) => (u: number) => clamp((p * (1 + FRONT) - u) / FRONT)

  let phase: Phase | null = null
  let since0 = 0, reached = 0, clicksSeen = 0, lampsLit = 0

  function frame(now: number) {
    const l = look()
    if (l.phase !== phase) {
      phase = l.phase
      since0 = now
      clicksSeen = 0
      lampsLit = 0
    }
    const t = still ? (phase === 'wind' ? 0 : SETTLED) : now - since0
    C = document.documentElement.dataset.theme === 'night' ? NIGHT : DAY
    ctx!.clearRect(0, 0, canvas.width, canvas.height)

    const hx = Math.round((gridW - GROUP) / 2), mx = hx + MACHINE.dx, my = BENCH - MACHINE.h
    const kx = hx + AXIS.x, ky = HER_TOP + AXIS.y
    const brace: Point = [21, 36]
    const blinking = t % 2600 > 2480 && !still
    const easy = [0, 1, 1, 0][Math.floor(t / 500) % 4]
    drawBench(mx)

    if (phase === 'wind') {
      const clicks = Math.max(0, Math.floor((t - PUSH) / TURN) + 1)
      const tick = clicks ? t - PUSH - (clicks - 1) * TURN : Infinity
      const p = l.progress
      let eighth = 0
      for (let m = t % TURN; m >= HOLD[eighth]; eighth++) m -= HOLD[eighth]
      const wing = Math.round(-AXIS.reach * Math.cos((eighth / 8) * Math.PI * 2))
      // a click lights the lamps there are to light; with nothing to measure against, one lamp runs along
      if (clicks !== clicksSeen || still || t < FRAME) {
        clicksSeen = clicks
        lampsLit = p === null ? (clicks - 1) % LAMPS : Math.max(lampsLit, Math.floor(p * LAMPS))
      }
      const lamps = Array.from({ length: LAMPS }, (_, i) => {
        const newest = i === (p === null ? lampsLit : lampsLit - 1)
        const on = p === null ? newest && clicks > 0 : i < lampsLit
        return on ? (newest && tick < 90 ? C.lit : C.amber) : C.off
      })
      const awake = p === null ? 0 : lampsLit
      const pushing = eighth >= 1 && eighth <= 4
      const face: Face = pushing && p !== null && p >= 0.5 ? 'strain' : blinking ? 'blink' : 'open'
      const shake = tick < 80 ? (clicks % 2 ? 1 : -1) : 0
      drawHer(hx, HER_TOP, build('q3', { face, reach: { far: [AXIS.x, AXIS.y + wing], near: brace }, dip: DIP[eighth], lean: LEAN[eighth], hair: pushing ? 2 : 1 }))
      drawMachine(mx + shake, my, { ball: tick < 120 ? C.amber : C.off, lamps, eyes: [awake >= 3 ? 'open' : 'shut', awake >= 5 ? 'open' : 'shut'], face: awake >= 3 ? C.face : C.faceDim })
      drawKey(kx, ky, wing, mx + shake)
      blit(kx - 2, ky + wing - 2, FIST, { O: PAL.O, w: PAL.g, s: PAL.G })
      if (tick < 160) for (const [dx, dy] of [[-0.7, -1], [0, -1.2], [0.7, -1]]) for (let s = 0; s < 2; s++) put(kx + 2 + dx * (5 + s + Math.floor(tick / 80)), ky - AXIS.reach - 1 + dy * (4 + s + Math.floor(tick / 80)), C.tick)
      if (awake < 3) drawZ(t, mx, my)
      if (p === null) {
        // no estimate: the ink runs through the name and out again
        const u = ((t % 2600) / 2600) * 2
        drawName(x => (still ? 0 : Math.min(soak(u)(x), 1 - soak(u - 1)(x))), C.ink, hop(tick, 90, 1))
      } else {
        reached = p
        drawName(soak(p), C.ink, hop(tick, 90, 1))
      }
    } else if (phase === 'ready') {
      const up = Math.floor(Math.max(0, t - 130) / 150) % 2
      const cheering = t < 1350
      drawHer(hx, HER_TOP, cheering
        ? build('q3', t < 130 ? { face: 'open', reach: { far: [32, 27], near: brace }, dip: 1, lean: -1, hair: 1 } : { face: 'smile', reach: { far: [32, t < 200 ? 22 : 18 + up], near: brace }, dip: up - 1, lean: -1, hair: 1 + up })
        : build('q3', { face: blinking ? 'blink' : 'smile', head: 'front', reach: { far: [25, 34], near: [22, 34] }, hair: easy }))
      const hopping = [0, -2, -2, -1, 0][Math.min(4, Math.floor(t / 60))]
      const eye: Eye = blinking ? 'shut' : 'happy'
      drawMachine(mx, my + hopping, { ball: Math.floor(t / 250) % 2 && !still ? C.lit : C.green, lamps: Array<string>(LAMPS).fill(t < 120 ? C.lit : C.green), eyes: [eye, eye], face: C.face })
      drawKey(kx, ky, Math.round(-AXIS.reach * Math.cos((Math.min(4, Math.floor(t / 90)) / 8) * Math.PI * 2)), mx)
      if (t < 400) burst(mx + 14, my - 4 + hopping, 5 + t / 100)
      drawName(soak(reached + (1 - reached) * clamp(t / 250)), C.ink, hop(t, 150, 2))
    } else if (phase === 'fail') {
      // the spring jumps out of the machine; she starts back, then stands there worried. The name turns red and slumps.
      const jolt = t < 900
      const face: Face = jolt ? 'shock' : blinking ? 'blink' : 'worry'
      drawHer(hx, HER_TOP, build('q3', jolt
        ? { face, reach: { far: [31, 22], near: [21, 31] }, lean: t < 80 ? -1 : -2, dip: t < 240 ? -1 : 0, hair: t < 240 ? 0 : 2 }
        : { face, reach: { far: [25, 34], near: [22, 34] }, hair: easy }))
      const spring = [3, 8, 13, 11, 8, 10, 9][Math.min(6, Math.floor(t / 70))]
      for (let i = 0; i < spring; i++) blit(mx + 20 + [0, 1, 2, 1][i % 4], my - 1 - i, [i % 2 ? 'OmmO' : 'OHmO'], { O: C.O, m: C.metal, H: C.metalHi })
      const shake = t < 320 ? (Math.floor(t / 60) % 2 ? 1 : -1) : 0
      const pulse = still || t < 900 || t % 1600 < 1100
      drawMachine(mx + shake, my, { ball: pulse ? C.red : C.off, lamps: Array<string>(LAMPS).fill(C.off).fill(C.red, 0, 1), eyes: ['cross', 'cross'], face: C.red })
      drawKey(kx, ky, -AXIS.reach + 1, mx + shake)
      if (jolt) blit(hx + 33, HER_TOP + 8 - (t < 110 ? 2 : 0), BANG, { x: C.red })
      else blit(hx + 17, HER_TOP + 14 + (still ? 0 : Math.floor(t / 400) % 3), SWEAT, { c: PAL.c, C: PAL.C, w: PAL.w })
      drawName(u => clamp((t / 350) * (1 + FRONT) / FRONT - u / FRONT), C.red, k => Math.round([0, 1, 0, 2, 1, 0, 1][k % 7] * clamp((t - 200 - k * 30) / 120)))
    } else {
      drawHer(hx, HER_TOP, build('q3', { face: blinking ? 'blink' : 'open', reach: { far: [25, 34], near: [22, 34] }, hair: easy }))
      drawMachine(mx, my, { ball: C.off, lamps: Array<string>(LAMPS).fill(C.off), eyes: ['shut', 'shut'], face: C.faceDim })
      drawKey(kx, ky, -AXIS.reach, mx)
      drawZ(t, mx, my)
      reached = 0
      drawName(() => 0, C.ink, () => 0)
    }
  }
  const drawZ = (t: number, mx: number, my: number) => {
    const u = still ? 0.5 : (t % 1600) / 1600
    blit(mx + MACHINE.w - 2 + u * 4, my - 4 - u * 10, ZED[u < 0.4 ? 's' : 'm'], { z: u < 0.6 ? C.tick : C.dim })
  }
  // a hop running along the letters
  const hop = (t: number, ms: number, px: number) => (k: number) => (!still && t - k * 45 >= 0 && t - k * 45 < ms ? -px : 0)

  let raf = 0, last = -1
  const tick = (now: number) => {
    const n = Math.floor(now / FRAME)
    if (n !== last && gridW) {
      last = n
      frame(now)
    }
    raf = requestAnimationFrame(tick)
  }
  fit()
  const resize = new ResizeObserver(fit)
  resize.observe(box)
  raf = requestAnimationFrame(tick)
  return () => {
    cancelAnimationFrame(raf)
    resize.disconnect()
  }
}
