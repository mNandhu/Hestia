// How a service's state reads: shared by the chrome (fleet bar, Hestia, favicon) and the pages.
// Labels are plain states; actions keep the API's names (Start, Stop, Restart). Spec: docs/design/README.md.
import type { ServiceView } from '../api/client'
import type { SpriteName } from '../pixel/sprites'

// 'unmanaged' (not managed) is also the prototype's CSS class (docs/design/prototype.html): ui.css keeps its names.
export type Tone = 'awake' | 'change' | 'fail' | 'sleep' | 'unknown' | 'unmanaged'
export type Action = 'start' | 'stop' | 'restart'

/** Driver services: Hestia starts and stops them. `driver: none` is "Not managed" (proxied only): Hestia
 * never starts or stops it, so it doesn't know whether it's up. */
export const managed = (s: ServiceView) => s.driver !== 'none'

export function tone(s: ServiceView): Tone {
  switch (s.state) {
    case 'ready': return 'awake'
    case 'starting': case 'stopping': return 'change'
    case 'failed': return 'fail'
    case 'unknown': return 'unknown'
    case 'cold': return 'sleep'
    default: return 'unmanaged'
  }
}

export function stateLabel(s: ServiceView): string {
  switch (s.state) {
    case 'ready': return s.ready_assumed ? 'Awake*' : 'Awake'
    case 'starting': return 'Waking'
    case 'stopping':
      // A stop that waits: for open sockets first (they don't end on their own), else for requests.
      if (s.draining) return s.open_sockets ? 'Waiting for sockets to close' : 'Waiting for requests to finish'
      return 'Going to sleep'
    case 'cold': return s.held ? 'Kept off' : 'Asleep'
    case 'failed': return 'Failed'
    case 'unknown': return 'Unknown'
    default: return 'Not managed'
  }
}

/** The sprite for a settled state; starting/stopping show the loader instead. */
export const spriteFor = (s: ServiceView): SpriteName =>
  s.state === 'ready' ? 'sun' : s.state === 'cold' ? 'moon' : s.state === 'failed' ? 'x' : s.state === 'unknown' ? 'q' : 'plug'

/** The Services filter groups. */
export const groups = {
  all: () => true,
  awake: (s: ServiceView) => s.state === 'ready',
  changing: (s: ServiceView) => s.state === 'starting' || s.state === 'stopping',
  asleep: (s: ServiceView) => s.state === 'cold',
  issues: (s: ServiceView) => s.state === 'failed' || s.state === 'unknown',
} satisfies Record<string, (s: ServiceView) => boolean>
export type Group = keyof typeof groups

/** Whether an action makes sense now (buttons disable otherwise; the API is the final word). */
export function can(s: ServiceView, a: Action): boolean {
  if (!managed(s)) return false
  if (a === 'start') return s.state === 'cold' || s.state === 'failed' || s.state === 'unknown'
  // while starting, a stop cancels the start (D42)
  if (a === 'stop') return s.state === 'ready' || s.state === 'unknown' || s.state === 'failed' || s.state === 'starting'
  return s.state === 'ready'
}

/** Whether "Keep off" makes sense now: a stop that also holds, so an asleep service can take it too. */
export const canHold = (s: ServiceView) => managed(s) && !s.held && (s.state === 'cold' || can(s, 'stop'))

/** Whether another node (D40) or other arguments (D41) can be chosen now: not while it is stopping. A start in
 * progress is cancelled and begun again with them. */
export const canChange = (s: ServiceView) => managed(s) && (s.current_operation === null || s.current_operation === 'start')

/** 45s, 4m 48s, 3h 12m. */
export function dur(sec: number): string {
  sec = Math.max(0, Math.round(sec))
  if (sec < 60) return `${sec}s`
  const m = Math.floor(sec / 60), r = sec % 60
  if (m < 60) return r ? `${m}m ${r}s` : `${m}m`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

/** A duration in seconds with one decimal under 10 s: 6.8s, 64s. */
export const secs = (x: number | null | undefined) => (x == null ? 'Never' : `${x < 10 ? x.toFixed(1) : Math.round(x)}s`)

/** `obj[id]` for a user-chosen id: only own keys, never the prototype's (`constructor`, `__proto__`). */
export const own = <T>(obj: Record<string, T> | null | undefined, id: string): T | undefined =>
  obj && Object.hasOwn(obj, id) ? obj[id] : undefined

export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
