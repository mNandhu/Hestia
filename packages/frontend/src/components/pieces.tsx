// Pixel pieces shared by Services, the service page and Activity (ported from the prototype's `look`,
// `strip`, `idle` and `evt`; same markup and classes).
import { memo } from 'react'
import type { OperationRecord, ServiceView } from '../api/client'
import { serverTime } from '../lib/clock'
import { serving, type LiveService } from '../api/liveState'
import { transition } from '../lib/changes'
import { asleepFor, eventText, idleCommand, segments, sleepsIn } from '../lib/look'
import { dur, spriteFor } from '../lib/state'
import { historyCells, type History } from '../lib/history'
import type { Cell } from '../lib/strip'
import { Loader, Sprite } from '../pixel/sprites'

/** The state sprite (a loader while waking or going to sleep), `size` px; plays the wake/sleep transition. */
export function StateSprite({ s, now, size = 21, loaderCell }: { s: LiveService; now: number; size?: number; loaderCell?: number }) {
  const fx = transition(s)
  const cell = loaderCell ?? Math.round((size * 2) / 7)
  const inner =
    s.state === 'starting' ? <Loader cell={cell} color="var(--change)" />
      : s.state === 'stopping' ? <Loader cell={cell} reverse color="var(--change)" />
        : <Sprite name={spriteFor(s)} size={size} busy={s.state === 'ready' && serving(s, now) > 0} />
  return <span className={`sp ${fx.cls}`} style={fx.style}>{inner}</span>
}

export type StripProps = {
  s: ServiceView
  history: History
  now: number
  /** When the server started (`useServerStart`, read once per page). */
  since: number | null
  big?: boolean
}

/** The last 6 hours: 36 blocks of 10 minutes; the newest stamps in on wake. */
export function Strip({ s, history, now, since, big }: StripProps) {
  const fx = transition(s)
  const cells = historyCells(history, { state: s.state, now: serverTime(now) / 1000, since })
  const label = s.state === null ? 'No wake or sleep history' : `Last 6 hours: ${describe(cells)}`
  return (
    <div className={`strip${big ? ' big' : ''}`} title={s.state === null ? label : 'Last 6 hours'} role="img" aria-label={label} style={fx.style}>
      {cells.map((c, i) => (
        <i key={i} className={`${c}${fx.cls === 'fx-wake' && i === cells.length - 1 ? ' stamp' : ''}`} />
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
export function Idle({ s, now }: { s: LiveService; now: number }) {
  if (s.state === 'cold') {
    const t = asleepFor(s, now)
    return t != null ? <span className="muted">Asleep {dur(t)}</span> : null
  }
  if (s.state !== 'ready') return null
  if (serving(s, now) || s.waiting) return <span>Busy</span> // queued requests keep it awake too
  const command = idleCommand(s, now)
  const note = command && <span className={`note${s.idle_command?.state === 'failed' ? ' bad' : ''}`}>{command}</span>
  if (s.idle_timeout_s == null) return <><span>Never sleeps</span>{note}</>
  const left = sleepsIn(s, now) ?? 0
  const { n, on, low } = segments(left, s.idle_timeout_s)
  return (
    <>
      <span>Sleeps in {dur(left)}</span>
      <div className={`segs${low ? ' low' : ''}`} aria-hidden="true">
        {Array.from({ length: n }, (_, i) => <i key={i} className={i < on ? 'on' : ''} />)}
      </div>
      {note}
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

/** What a page shows while it waits for the first snapshot. */
export const Loading = () => <div className="panel empty"><Loader cell={5} /></div>

/** The strip's time axis. */
export const Axis = () => (
  <div className="axis" aria-hidden="true"><span>6h ago</span><span>4h</span><span>2h</span><span>now</span></div>
)
