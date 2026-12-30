// The one-line reasons and counters next to a service's state, shared by the Services list, the service
// page and Activity. Counters tick between stream updates from `at` (when the view arrived).
import { idleNow, serving, type LiveService } from '../api/liveState'
import type { OperationRecord, ServiceView } from '../api/client'
import { dur, plural, secs } from './state'

/** `cooldown_s` advanced to `now` (ms). */
export const cooldownNow = (s: LiveService, now: number) => Math.max(0, s.cooldown_s - Math.max(0, now - s.at) / 1000)

/** `state_age_s` advanced to `now` (ms). */
const stateAgeNow = (s: LiveService, now: number) =>
  s.state_age_s == null ? null : s.state_age_s + Math.max(0, now - s.at) / 1000

/** Seconds until it goes to sleep, or null when it won't (busy or requests queued, never sleeps, not awake). */
export function sleepsIn(s: LiveService, now: number): number | null {
  if (s.state !== 'ready' || serving(s, now) > 0 || s.waiting > 0 || s.idle_timeout_s == null) return null
  return Math.max(0, s.idle_timeout_s - idleNow(s, now))
}

/** The idle command (D33) of a service that is awake and unused: when it runs, or how it went. */
export function idleCommand(s: LiveService, now: number): string | null {
  if (!s.idle_command || s.state !== 'ready' || serving(s, now) > 0 || s.waiting > 0) return null
  switch (s.idle_command.state) {
    case 'running': return 'Idle command running'
    case 'done': return 'Idle command completed'
    case 'failed': return 'Idle command failed'
    default: return `Idle command in ${dur(s.idle_command.after_s - idleNow(s, now))}`
  }
}

/** "command_failed, exit 1". */
export const errorLine = (e: NonNullable<ServiceView['last_error']>) =>
  `${e.kind}${e.exit_code != null ? `, exit ${e.exit_code}` : ''}`

export type ReasonCtx = {
  now: number
}

/** "Tunnel down: exit 255", or null while it's up, still connecting for the first time or absent. */
export const tunnelDown = (s: ServiceView) =>
  s.tunnel && !s.tunnel.up && s.tunnel.last_error ? `Tunnel down: ${s.tunnel.last_error}` : null

/** The line under the state label: "Serving 2", "Idle 4m", "Wakes on the next request", ... */
export function reason(s: LiveService, { now }: ReasonCtx): string | null {
  const tunnel = tunnelDown(s)
  if (tunnel) return tunnel
  switch (s.state) {
    case 'ready':
      if (s.ready_assumed) return '*No readiness check, so assumed awake'
      return serving(s, now) ? `Serving ${serving(s, now)}` : `Idle ${dur(idleNow(s, now))}`
    case 'starting': {
      const age = stateAgeNow(s, now)
      if (s.usual_start_s != null) {
        const usual = `usually ${dur(Math.max(1, s.usual_start_s))}`
        return age == null ? `Usually ${dur(Math.max(1, s.usual_start_s))}` : `${dur(age)}, ${usual}`
      }
      if (s.start_timeout_s == null) return null
      const timeout = dur(s.start_timeout_s)
      return age == null ? `Up to ${timeout}` : `${dur(age)} of ${timeout}`
    }
    case 'stopping': {
      if (!s.draining) return 'Waiting for it to stop'
      const requests = s.in_flight - s.open_sockets
      if (!s.open_sockets) return `Letting ${requests} finish`
      const sockets = `${plural(s.open_sockets, 'socket')} open`
      return requests ? `${sockets}, ${plural(requests, 'request')} in flight` : sockets
    }
    case 'cold':
      return s.problems[0]?.message ?? (s.held ? 'Requests do not start it' : 'Wakes on the next request')
    case 'failed':
      return s.last_error ? errorLine(s.last_error) : 'The last start failed'
    case 'unknown':
      return s.problems[0]?.message ?? s.last_observation?.detail ?? "Can't read its state"
    default:
      return null
  }
}

/** How long it has been asleep: the server's age of the `cold` state, advanced to `now` (ms). */
export const asleepFor = (s: LiveService, now: number): number | null => (s.state === 'cold' ? stateAgeNow(s, now) : null)

/** The idle countdown: one segment per minute left (scaled down past 15 minutes), amber near the end. */
export function segments(left: number, timeout: number): { n: number; on: number; low: boolean } {
  const n = Math.max(1, Math.min(15, Math.ceil(timeout / 60)))
  const on = Math.min(n, Math.ceil((n * left) / timeout))
  return { n, on, low: on <= Math.ceil(n / 3) }
}

// --- start/stop history lines ---

const WHAT = {
  start: { ok: 'Woke up', error: 'Failed to wake', cancelled: 'Start cancelled' },
  stop: { ok: 'Went to sleep', error: 'Failed to stop', cancelled: 'Stop cancelled' },
} as const
const WHY = { request: 'A request came in', idle: 'Idle timeout', manual: 'From the dashboard' } as const

/** "Woke up" / "A request came in, took 6.8s". */
export function eventText(o: OperationRecord): { what: string; why: string } {
  const tail =
    o.outcome === 'ok' ? `took ${secs(o.duration_s)}`
      : o.outcome === 'cancelled' ? `after ${secs(o.duration_s)}`
        : o.error ? errorLine(o.error) : 'failed'
  // What its `choose` command decided (D43): "compute3, GPU 1: 21.4 GB free"
  const choice = o.choice ? `. ${o.choice.label}${o.choice.reason ? `: ${o.choice.reason}` : ''}` : ''
  return { what: WHAT[o.kind][o.outcome], why: `${WHY[o.trigger]}${o.force ? ', forced' : ''}, ${tail}${choice}` }
}

/** The newest successful start's duration. */
export const lastStart = (ops: readonly OperationRecord[]) => ops.find(o => o.kind === 'start' && o.outcome === 'ok')?.duration_s ?? null
