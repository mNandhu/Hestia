// The "starting up" page (P5.5), served by the proxy listener in place of a sleeping service's page: Hestia winds the
// service awake, its name fills up as it starts, and the page reloads into the app once it's ready.
import { useEffect, useRef, useState } from 'react'
import { Wordmark } from '../pixel/Wordmark'
import { useReducedMotion } from '../ui/motion'
import { STALLED_MS, view, type WakeStatus } from './model'
import { playScene, type Look } from './scene'

const POLL_MS = 1000
/** How often the seconds on the page are looked at; they count on between polls. */
const CLOCK_MS = 200

/** A status and when its state began, on this page's clock. */
type Seen = { status: WakeStatus; since: number; tookS: number | null }

function follow(prev: Seen | null, status: WakeStatus): Seen {
  const since = performance.now() - status.for_s * 1000
  // the same stay in the same state: keep the earlier estimate, so the seconds never run backwards
  if (prev && prev.status.state === status.state && since - prev.since < 2000) return { status, since: Math.min(prev.since, since), tookS: prev.tookS }
  return { status, since, tookS: prev?.status.state === 'starting' && status.state === 'ready' ? (since - prev.since) / 1000 : null }
}

export function Wake({ id }: { id: string }) {
  const [seen, setSeen] = useState<Seen | null>(null)
  const [now, setNow] = useState(() => performance.now())
  const [lost, setLost] = useState(false)

  useEffect(() => {
    let stopped = false
    let timer = 0
    const look = async () => {
      try {
        const r = await fetch(`/_hestia/status/${encodeURIComponent(id)}`, { cache: 'no-store' })
        if (r.status === 404 && id && (await r.json().catch(() => null))?.error === 'unknown service') {
          // Removed or renamed: let the proxy answer (once, after a pause; never in a loop on a bad id).
          timer = window.setTimeout(() => location.reload(), STALLED_MS)
          return
        }
        if (!r.ok) throw new Error(String(r.status))
        if (!stopped) {
          const status = (await r.json()) as WakeStatus
          setSeen(prev => follow(prev, status))
          setNow(performance.now())
          setLost(false)
        }
      } catch {
        if (!stopped) setLost(true)
      }
      if (!stopped) timer = window.setTimeout(look, POLL_MS)
    }
    void look()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [id])

  useEffect(() => {
    const timer = window.setInterval(() => setNow(performance.now()), CLOCK_MS)
    return () => clearInterval(timer)
  }, [])

  const v = seen ? view({ ...seen.status, for_s: Math.max(0, now - seen.since) / 1000 }, seen.tookS) : null
  const reloadAfter = v?.reloadAfterMs ?? null
  useEffect(() => {
    if (reloadAfter == null) return
    const t = window.setTimeout(() => location.reload(), reloadAfter)
    return () => clearTimeout(t)
  }, [reloadAfter])
  const title = v?.title ?? `Waking ${id}`
  useEffect(() => {
    document.title = `${title} · Hestia`
  }, [title])

  const canvas = useRef<HTMLCanvasElement>(null)
  const look = useRef<Look>({ phase: 'wait', progress: null })
  const phase = v?.phase ?? 'wait', progress = v?.progress ?? null
  useEffect(() => {
    look.current = { phase, progress }
  }, [phase, progress])
  const still = useReducedMotion()
  useEffect(() => (canvas.current ? playScene(canvas.current, id, () => look.current, still) : undefined), [id, still])

  return (
    <main className="wake">
      <Wordmark height={40} className="wake-mark" />
      <h1 className="sr-only" aria-live="polite">{title}</h1>
      <div className="wake-scene" aria-hidden="true">
        <canvas ref={canvas} />
      </div>
      {progress != null && (
        <div className="sr-only" role="progressbar" aria-label="Start progress against how long it usually takes" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(progress * 100)} />
      )}
      <p className="wake-line">{lost ? "Can't reach Hestia. Retrying." : (v?.line ?? "Checking if it's already running")}</p>
      {v?.note && !lost && <p className="wake-note">{v.note}</p>}
      {v?.retry && !lost && (
        <button className="btn ink notch" onClick={() => location.reload()}>Try again</button>
      )}
      <p className="wake-foot mono">{location.host}{location.pathname}</p>
    </main>
  )
}
