// When each service last changed state, as seen on the live stream: for the wake/sleep transitions (played
// once, ~0.8 s) and "Waking 22s of 2m". Only a change seen happening counts: a snapshot (first connect,
// reconnect) records states without a time, so a reload or reconnect replays nothing and claims no elapsed time.
import type { CSSProperties } from 'react'
import type { LifecycleState, ServiceView } from '../api/client'

type Seen = { state: LifecycleState | null; at: number | null }
const seen = new Map<string, Seen>()

/** Called by the stream (api/live.tsx) before it stores services: `snapshot` for a full snapshot. */
export function trackStates(list: readonly ServiceView[], at: number, snapshot: boolean) {
  if (snapshot) {
    // Anything may have happened while disconnected (even a restart back into the same state): start over.
    seen.clear()
    for (const s of list) seen.set(s.id, { state: s.state, at: null })
    return
  }
  for (const s of list) {
    const was = seen.get(s.id)
    if (was?.state === s.state) continue
    seen.set(s.id, { state: s.state, at: snapshot || !was ? null : at })
  }
}

export const forgetState = (id: string) => seen.delete(id)

/** The stream closed (signed out, provider gone). */
export const resetStates = () => seen.clear()

/** When the service entered its current state (ms), if that was seen on the stream. */
export function stateSince(s: ServiceView): number | null {
  const e = seen.get(s.id)
  return e && e.state === s.state ? e.at : null
}

const FX_MS = 800

/** The transition to play on the service's sprite and strip: `cls` for the wrapper, `style` with a negative
 * delay so a re-render (or a remounted row) resumes the animation instead of restarting it. */
export function transition(s: ServiceView, now = Date.now()): { cls: '' | 'fx-wake' | 'fx-sleep'; style?: CSSProperties } {
  const since = stateSince(s)
  if (since == null || (s.state !== 'ready' && s.state !== 'cold')) return { cls: '' }
  const t = now - since
  if (t < 0 || t >= FX_MS) return { cls: '' }
  return { cls: s.state === 'ready' ? 'fx-wake' : 'fx-sleep', style: { '--t': `-${(t / 1000).toFixed(2)}s` } as CSSProperties }
}
