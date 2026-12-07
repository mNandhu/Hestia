// The "starting up" page (P5.5): what to show for one look at `/_hestia/status/<id>`. Pure, so it's tested
// without a browser (model.test.ts).
import type { Mood } from '../pixel/hestia'
import type { SpriteName } from '../pixel/sprites'
import { dur } from '../lib/state'

/** `GET /_hestia/status/<id>` on the proxy listener. */
export type WakeStatus = {
  id: string
  state: 'cold' | 'starting' | 'ready' | 'stopping' | 'failed' | 'unknown' | null
  /** Seconds in this state. */
  for_s: number
  /** How long the last good start took, if any. */
  expected_s: number | null
  /** Why the last start failed: kind and exit code only (never command output). */
  error: { kind: string; exit_code: number | null } | null
  /** A failed start backs off: seconds until a request may wake it again. */
  retry_in_s: number
  /** Something is under way (a wake, a start, a stop, a look). */
  waking: boolean
}

export type WakeView = {
  title: string
  line: string
  /** What she says above the panel. */
  speech: string
  mood: Mood
  sprite: SpriteName | 'loader'
  tone: 'change' | 'awake' | 'fail' | 'sleep'
  /** 0..1 against the last start's time; null when there's nothing to measure against. */
  progress: number | null
  /** Reload the page after this long: into the app once it's ready, or to wake it again when nothing is
   * waking it (it was stopped meanwhile, or the wake was refused). */
  reloadAfterMs: number | null
  /** Offer "Try again". */
  retry: boolean
}

const clock = (s: number) => {
  const t = Math.max(0, Math.floor(s))
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`
}

/** Long enough to see the sun. */
export const READY_MS = 700
/** Nothing is waking it: load the page again (which wakes it), at most this often. */
export const STALLED_MS = 4000

export function view(s: WakeStatus): WakeView {
  const v = viewFor(s)
  const stalled = !s.waking && (s.state === 'cold' || s.state === 'unknown')
  return stalled ? { ...v, reloadAfterMs: STALLED_MS } : v
}

function viewFor(s: WakeStatus): WakeView {
  const base = { reloadAfterMs: null, retry: false, progress: null }
  switch (s.state) {
    case 'ready':
    case null: // not managed: nothing to wait for
      return { ...base, title: `${s.id} is awake`, line: 'Opening it now.', speech: `${s.id} is up. In you go.`, mood: 'quiet', sprite: 'sun', tone: 'awake', reloadAfterMs: READY_MS }
    case 'failed':
      return {
        ...base,
        title: `${s.id} didn't start`,
        line: `${s.error ? errorText(s.error) : 'The start failed.'}${s.retry_in_s > 0 ? ` Trying again is possible in ${dur(Math.ceil(s.retry_in_s))}.` : ''}`,
        speech: `${s.id} won't start${s.error ? `: ${errorText(s.error)}` : '.'}`,
        mood: 'alarmed',
        sprite: 'x',
        tone: 'fail',
        retry: s.retry_in_s <= 0,
      }
    case 'stopping':
      return { ...base, title: `${s.id} is going to sleep`, line: 'It wakes again as soon as it has stopped.', speech: `Letting ${s.id} settle first, then waking it.`, mood: 'busy', sprite: 'loader', tone: 'change' }
    case 'unknown':
      return { ...base, title: `Checking ${s.id}`, line: 'Looking whether it is already running.', speech: `Is ${s.id} up? Checking.`, mood: 'busy', sprite: 'loader', tone: 'change' }
    case 'cold':
    case 'starting': {
      const took = s.expected_s
      const elapsed = s.state === 'starting' ? s.for_s : 0
      const line = took
        ? `${clock(elapsed)} so far. Last time it took ${clock(took)}.`
        : `${clock(elapsed)} so far. This page opens it when it's ready.`
      return {
        ...base,
        title: `Waking ${s.id}`,
        line,
        speech: elapsed > (took ?? Infinity) * 1.5 ? `${s.id} is slower than last time. Still waiting.` : `Waking ${s.id}. Hang on.`,
        mood: 'busy',
        sprite: 'loader',
        tone: 'change',
        progress: took ? Math.min(0.97, elapsed / took) : null,
      }
    }
  }
}

function errorText(e: { kind: string; exit_code: number | null }) {
  return e.exit_code != null ? `${e.kind}, exit ${e.exit_code}.` : `${e.kind}.`
}
