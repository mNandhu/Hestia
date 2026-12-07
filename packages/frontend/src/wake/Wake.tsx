// The "starting up" page (P5.5), served by the proxy listener in place of a sleeping service's page: Hestia
// peeks over a panel while the service wakes, and the page reloads into the app once it's ready.
import { use, useEffect, useRef, useState } from 'react'
import { SpeechBubble } from '../pixel/Peek'
import { peekTop } from '../pixel/hestia'
import { Loader, Sprite } from '../pixel/sprites'
import { HerContext, usePeek } from '../pixel/usePeek'
import { Wordmark } from '../pixel/Wordmark'
import { STALLED_MS, view, type WakeStatus } from './model'

const POLL_MS = 1000
const CELLS = 24
// Bigger than on the dashboard's empty states: she's the page.
const SCALE = 3

export function Wake({ id }: { id: string }) {
  const [status, setStatus] = useState<WakeStatus | null>(null)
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
          setStatus((await r.json()) as WakeStatus)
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

  const v = status ? view(status) : null
  const reloadAfter = v?.reloadAfterMs ?? null
  useEffect(() => {
    if (reloadAfter == null) return
    const t = window.setTimeout(() => location.reload(), reloadAfter)
    return () => clearTimeout(t)
  }, [reloadAfter])
  useEffect(() => {
    document.title = v ? `${v.title} · Hestia` : `Waking ${id} · Hestia`
  }, [v, id])

  const back = useRef<HTMLDivElement>(null), front = useRef<HTMLDivElement>(null)
  const { claim } = use(HerContext)
  useEffect(claim, [claim])
  usePeek(back, front, v?.mood ?? 'busy', SCALE)
  const top = peekTop(SCALE)
  const filled = v?.progress != null ? Math.round(v.progress * CELLS) : 0

  return (
    <main className="wake">
      <Wordmark height={40} className="wake-mark" />
      <div className="empty-wrap with-bubble wake-wrap">
        <SpeechBubble className="empty-bubble">{lost ? "Can't reach Hestia. Retrying." : (v?.speech ?? `Waking ${id}.`)}</SpeechBubble>
        <div className="pk" ref={back} style={{ top }} aria-hidden="true" />
        <section className="panel empty wake-panel">
          <div className="wake-sprite">
            {!v || v.sprite === 'loader' ? <Loader cell={10} color="var(--change)" /> : <Sprite name={v.sprite} size={42} />}
          </div>
          <h1 className={`state ${v?.tone ?? 'change'}`} aria-live="polite">{v?.title ?? `Waking ${id}`}</h1>
          <p>{v?.line ?? 'Asking Hestia how it is going.'}</p>
          {v?.progress != null && (
            <div className="wake-strip" role="progressbar" aria-label="Start progress against the last start" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(v.progress * 100)}>
              {Array.from({ length: CELLS }, (_, i) => <i key={i} className={i < filled ? 'on' : ''} />)}
            </div>
          )}
          {v?.retry && (
            <button className="btn ink notch" onClick={() => location.reload()}>Try again</button>
          )}
        </section>
        <div className="pk front" ref={front} style={{ top }} aria-hidden="true" />
      </div>
      <p className="wake-foot mono">{location.host}{location.pathname}</p>
    </main>
  )
}
