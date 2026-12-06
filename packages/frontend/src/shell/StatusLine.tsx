import { useEffect, useRef, useState } from 'react'
import { useConfigRevision, useConnection, useNow, useServices } from '../api/liveState'
import { useConfig, useMetrics } from '../api/queries'
import { SpeechBubble } from '../pixel/Peek'
import { useHestiaHover, usePeek, useHerElsewhere } from '../pixel/usePeek'
import { Loader, Sprite } from '../pixel/sprites'
import type { Mood } from '../pixel/hestia'
import { useBooted } from './bootContext'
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
  const over = useHestiaHover(back, !!mood && !hidden)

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
    <SpeechBubble className="status-bubble">
      {said.map((t, i) => (i % 2 ? <b key={i}>{t}</b> : t))}
    </SpeechBubble>
  )
}
