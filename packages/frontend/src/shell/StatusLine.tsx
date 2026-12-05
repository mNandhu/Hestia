import { useEffect, useRef, useState, type RefObject } from 'react'
import { useConfigRevision, useConnection, useNow, useServices } from '../api/live'
import { useConfig, useMetrics } from '../api/queries'
import { usePeek, useHerElsewhere } from '../pixel/Peek'
import { Loader, Sprite } from '../pixel/sprites'
import type { Mood } from '../pixel/hestia'
import { useBooted } from './boot'
import { herSays, moodOf } from './mood'

const EDITS = { exec: 'all edits allowed', routing: 'edits up to routing', tuning: 'edits up to tuning', off: 'edits off' } as const

/** The 28 px footer, always visible: connection, config revision, uptime, edit level, service count, key
 * hints; Hestia peeks over its left end. */
export function StatusLine() {
  const conn = useConnection()
  const services = useServices() ?? []
  const revision = useConfigRevision()
  const config = useConfig()
  const metrics = useMetrics()
  const now = useNow(1000)
  // uptime ticks from when the metrics were fetched
  const up = metrics.data ? metrics.data.uptime_s + (now - metrics.dataUpdatedAt) / 1000 : null
  return (
    <>
      <footer className="statusline">
        <span className="conn" role="status">
          {conn === 'live' ? <><Sprite name="dot" size={7} />connected</> : <><Loader cell={2} color="var(--change)" />{conn === 'connecting' ? 'connecting' : 'reconnecting'}</>}
        </span>
        {revision && <span className="rev">revision <b>{revision.slice(0, 8)}</b></span>}
        {up != null && <span>up <b>{Math.floor(up / 86400)}d {Math.floor((up % 86400) / 3600)}h</b></span>}
        {config.data && <span className="edits">{EDITS[config.data.edit_level]}</span>}
        <span><b>{services.length}</b> service{services.length === 1 ? '' : 's'}</span>
        <span className="keys">
          <kbd>↑</kbd><kbd>↓</kbd><span>select</span><kbd>enter</kbd><span>open</span>
          <kbd>s</kbd><kbd>x</kbd><kbd>r</kbd><span>start, stop, restart</span><kbd>/</kbd><span>search</span>
        </span>
      </footer>
      <StatusHer />
    </>
  )
}

// A failure or a dropped connection shows at once; other moods hold 3 s, so a brief change doesn't make her
// twitch. One-shot animations (the alarmed jolt) wait for the boot screen to go.
const HOLD_MS = 3000

function StatusHer() {
  const conn = useConnection()
  const services = useServices() ?? []
  const booted = useBooted()
  const hidden = useHerElsewhere()
  const back = useRef<HTMLDivElement>(null), front = useRef<HTMLDivElement>(null)
  const want = moodOf(services, conn)
  const [mood, setMood] = useState<{ m: Mood; at: number } | null>(null)

  useEffect(() => {
    if (!booted || mood?.m === want) return
    const wait = mood && want !== 'alarmed' && want !== 'curious' ? HOLD_MS - (Date.now() - mood.at) : 0
    const t = setTimeout(() => setMood({ m: want, at: Date.now() }), Math.max(0, wait))
    return () => clearTimeout(t)
  }, [booted, want, mood])

  usePeek(back, front, hidden ? null : (mood?.m ?? null), 2)
  const over = useHover(back, !!mood && !hidden)

  return (
    <>
      <div className="her" ref={back} hidden={hidden} aria-hidden="true" />
      <div className="her front" ref={front} hidden={hidden} aria-hidden="true" />
      {over && <Bubble />}
    </>
  )
}

/** Her speech bubble: the facts behind her mood, kept current while open. */
function Bubble() {
  const conn = useConnection()
  const services = useServices() ?? []
  const now = useNow(1000)
  const said = herSays(services, conn, now)
  return (
    <div className="bubble" role="status">
      <p>{said.map((t, i) => (i % 2 ? <b key={i}>{t}</b> : t))}</p>
      <svg width="12" height="12" viewBox="0 0 6 6" shapeRendering="crispEdges" aria-hidden="true">
        <path fill="var(--surface)" d="M1 0h4v1H4v1H3v1H2v1H1z" />
        <path fill="var(--ink)" d="M0 0h1v5H0zM1 5h1v1H1zM5 0h1v1H5zM4 1h1v1H4zM3 2h1v1H3zM2 3h1v1H2zM1 4h1v1H1z" />
      </svg>
    </div>
  )
}

// Hover is worked out from the pointer position over her head and shoulders: her layers stay
// click-through, so she never takes clicks from the page, and swapping frames can't strand the bubble.
// The last pointer position is kept across hides, so the answer is re-checked whenever she comes back.
const pointer: { x: number | null; y: number } = { x: null, y: 0 }

function useHover(el: RefObject<HTMLElement | null>, enabled: boolean) {
  const [over, setOver] = useState(false)
  useEffect(() => {
    if (!enabled) return
    const check = () => {
      const r = el.current?.getBoundingClientRect()
      const { x, y } = pointer
      setOver(!!r && r.width > 0 && x != null && x >= r.left + 2 && x <= r.right - 2 && y >= r.top + 20 && y <= r.bottom - 6)
    }
    const move = (e: PointerEvent) => {
      pointer.x = e.pointerType === 'mouse' ? e.clientX : null
      pointer.y = e.clientY
      check()
    }
    const leave = () => {
      pointer.x = null
      check()
    }
    const frame = requestAnimationFrame(check) // she just (re)appeared: where is the pointer now?
    addEventListener('pointermove', move, { passive: true })
    addEventListener('resize', check)
    document.documentElement.addEventListener('pointerleave', leave)
    return () => {
      cancelAnimationFrame(frame)
      removeEventListener('pointermove', move)
      removeEventListener('resize', check)
      document.documentElement.removeEventListener('pointerleave', leave)
    }
  }, [el, enabled])
  return enabled && over
}
