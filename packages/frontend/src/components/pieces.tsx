// Pixel pieces shared by Services, the service page and Activity (ported from the prototype's `look`,
// `strip`, `idle` and `evt`; same markup and classes).
import { memo } from 'react'
import type { OperationRecord, ServiceView } from '../api/client'
import { serverTime } from '../lib/clock'
import type { LiveService } from '../api/live'
import { useMetrics } from '../api/queries'
import { transition } from '../lib/changes'
import { asleepFor, eventText, segments, sleepsIn } from '../lib/look'
import { dur, spriteFor } from '../lib/state'
import { stripCells, type Cell } from '../lib/strip'
import { Loader, Sprite } from '../pixel/sprites'

/** The state sprite (a loader while waking or going to sleep), `size` px; plays the wake/sleep transition. */
export function StateSprite({ s, size = 21, loaderCell }: { s: ServiceView; size?: number; loaderCell?: number }) {
  const fx = transition(s)
  const cell = loaderCell ?? Math.round((size * 2) / 7)
  const inner =
    s.state === 'starting' ? <Loader cell={cell} color="var(--change)" />
      : s.state === 'stopping' ? <Loader cell={cell} reverse color="var(--change)" />
        : <Sprite name={spriteFor(s)} size={size} busy={s.state === 'ready' && s.in_flight > 0} />
  return <span className={`sp ${fx.cls}`} style={fx.style}>{inner}</span>
}

const CELL: Record<Cell, string> = { on: 'on', wake: 'wake', bad: 'bad', '': '', none: 'none', off: 'off' }

export type StripProps = {
  s: ServiceView
  ops: readonly OperationRecord[]
  capped: boolean
  /** Server start, unix s. */
  since: number | null
  now: number
  big?: boolean
}

/** The last 6 hours: 36 blocks of 10 minutes; the newest stamps in on wake. */
export function Strip({ s, ops, capped, since, now, big }: StripProps) {
  const fx = transition(s)
  const cells = stripCells({ ops, state: s.state, now: serverTime(now) / 1000, since, capped })
  const label = s.state === null ? 'Not managed: no wake or sleep history' : `Last 6 hours: ${describe(cells)}`
  return (
    <div className={`strip${big ? ' big' : ''}`} title={s.state === null ? 'Not managed: Hestia only forwards requests, so there is no wake or sleep history' : 'Last 6 hours'} role="img" aria-label={label} style={fx.style}>
      {cells.map((c, i) => (
        <i key={i} className={`${CELL[c]}${fx.cls === 'fx-wake' && i === cells.length - 1 ? ' stamp' : ''}`} />
      ))}
    </div>
  )
}

function describe(cells: Cell[]): string {
  const n = (c: Cell) => cells.filter(x => x === c).length * 10
  const parts = [[n('on'), 'awake'], [n('wake'), 'waking'], [n('bad'), 'failed starts'], [n('none'), 'no history']] as const
  return parts.filter(([m]) => m > 0).map(([m, w]) => `${dur(m * 60)} ${w}`).join(', ') || 'asleep'
}

/** The idle column: the countdown to sleep in pixel segments, "Busy", "Never sleeps", "Asleep 31m". */
export function Idle({ s, ops, now }: { s: LiveService; ops: readonly OperationRecord[]; now: number }) {
  if (s.state === 'cold') {
    const t = asleepFor(s, ops, now)
    return t != null ? <span className="muted">Asleep {dur(t)}</span> : null
  }
  if (s.state !== 'ready') return null
  if (s.in_flight || s.waiting) return <span>Busy</span> // queued requests keep it awake too
  if (s.idle_timeout_s == null) return <span>Never sleeps</span>
  const left = sleepsIn(s, now) ?? 0
  const { n, on, low } = segments(left, s.idle_timeout_s)
  return (
    <>
      <span>Sleeps in {dur(left)}</span>
      <div className={`segs${low ? ' low' : ''}`} aria-hidden="true">
        {Array.from({ length: n }, (_, i) => <i key={i} className={i < on ? 'on' : ''} />)}
      </div>
    </>
  )
}

type EventProps = { o: OperationRecord; who?: string; now: number }
const ago = ({ o, now }: EventProps) => `${dur(serverTime(now) / 1000 - o.started_at)} ago`

/** One start or stop: "Woke up" / "A request came in, took 6.8s" / "4m ago". `who` names the service.
 * Re-renders only when its "ago" text changes: Activity can list thousands, ticking every second. */
export const Event = memo(EventRow, (a, b) => a.o === b.o && a.who === b.who && ago(a) === ago(b))

function EventRow(p: EventProps) {
  const { o, who } = p
  const { what, why } = eventText(o)
  const sprite = o.outcome === 'error' ? 'x' : o.outcome === 'cancelled' ? 'q' : o.kind === 'start' ? 'sun' : o.kind === 'stop' ? 'moon' : 'q'
  return (
    <li>
      <Sprite name={sprite} />
      <span>
        <span>{who ? <><span className="who">{who}</span> {what[0].toLowerCase() + what.slice(1)}</> : what}</span>
        <div className="why">{why}</div>
      </span>
      <span className="when" title={new Date(o.started_at * 1000).toLocaleString()}>{ago(p)}</span>
    </li>
  )
}

/** The strip's time axis. */
export const Axis = () => (
  <div className="axis" aria-hidden="true"><span>6h ago</span><span>4h</span><span>2h</span><span>now</span></div>
)

/** When the server started (unix s), from the metrics' uptime: an uncapped history reaches back to it. */
export function useServerStart(): number | null {
  const m = useMetrics()
  return m.data ? serverTime(m.dataUpdatedAt) / 1000 - m.data.uptime_s : null
}
