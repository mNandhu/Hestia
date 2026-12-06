// State sprites on a 7×7 grid (same grid as the wordmark): sun = awake (rays flicker while requests are in
// flight), moon = asleep, x = failed, q = unknown, plug = not managed, dot = the live indicator. Always shown
// next to a text label, so they're aria-hidden. The pixel loader: 3×3 cells lighting in turn.
import type { CSSProperties } from 'react'

const SPRITES = {
  sun: {
    color: 'var(--awake)',
    rays: ['r..r..r', '.......', '.......', 'r.....r', '.......', '.......', 'r..r..r'],
    px: ['.......', '.......', '..xxx..', '..xxx..', '..xxx..', '.......', '.......'],
  },
  moon: { color: 'var(--sleep)', px: ['..xxx..', '.xx....', 'xx.....', 'xx.....', 'xx.....', '.xx....', '..xxx..'] },
  x: { color: 'var(--fail)', px: ['xx...xx', 'xxx.xxx', '.xxxxx.', '..xxx..', '.xxxxx.', 'xxx.xxx', 'xx...xx'] },
  q: { color: 'var(--ink-3)', px: ['.xxxxx.', 'xx...xx', '....xx.', '...xx..', '...xx..', '.......', '...xx..'] },
  plug: { color: 'var(--ink)', px: ['.x...x.', '.x...x.', 'xxxxxxx', 'xxxxxxx', '.xxxxx.', '..xxx..', '...x...'] },
  dot: { color: 'var(--awake)', px: ['.......', '.......', '..xxx..', '..xxx..', '..xxx..', '.......', '.......'] },
} satisfies Record<string, { color: string; px: string[]; rays?: string[] }>

export type SpriteName = keyof typeof SPRITES

const cells = (rows: string[], mark: string) =>
  rows.flatMap((row, y) => [...row].flatMap((c, x) => (c === mark ? [[x, y] as const] : [])))

/** A state sprite, `size` px square (use multiples of 7: 14 in lists, 21 in tables, 42 in headers). */
export function Sprite({ name, size = 14, busy = false }: { name: SpriteName; size?: number; busy?: boolean }) {
  const s: { color: string; px: string[]; rays?: string[] } = SPRITES[name]
  return (
    <svg className={`sprite${busy ? ' busy' : ''}`} viewBox="0 0 7 7" width={size} height={size} fill={s.color} aria-hidden="true">
      {cells(s.px, 'x').map(([x, y]) => <rect key={`${x},${y}`} x={x} y={y} width="1" height="1" />)}
      {cells(s.rays ?? [], 'r').map(([x, y]) => <rect key={`r${x},${y}`} className="ray" x={x} y={y} width="1" height="1" />)}
    </svg>
  )
}

/** The pixel loader: `cell` px per cell; `reverse` for going to sleep. */
export function Loader({ cell = 3, reverse = false, color }: { cell?: number; reverse?: boolean; color?: string }) {
  const style = { '--c': `${cell}px`, color } as CSSProperties
  return (
    <span className={`loader${reverse ? ' rev' : ''}`} style={style} aria-hidden="true">
      {Array.from({ length: 9 }, (_, i) => <i key={i} />)}
    </span>
  )
}

/** The wordmark's star alone (favicon, login sky). */
export const STAR = ['...x...', '...x...', '..xxx..', 'xxxxxxx', '..xxx..', '...x...', '...x...']
export const starRects = cells(STAR, 'x').map(([x, y]) => `<rect x="${x}" y="${y}" width="1" height="1"/>`).join('')
