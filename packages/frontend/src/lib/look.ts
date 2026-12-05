// The one-line reasons and counters next to a service's state, shared by the Services list, the service
// page and Activity. Counters tick between stream updates from `at` (when the view arrived).
import { idleNow, type LiveService } from '../api/live'
import type { OperationRecord, ServiceView } from '../api/client'
import { serverTime } from './clock'
import { dur, secs } from './state'

/** Registry defaults for fields left out of hestia.yml (`GET /api/v1/config` shows the file as written). */
export const DEFAULTS = { start_timeout_s: 120, max_waiting: 100 }

/** A setting from the config file, or its default. */
export function setting<K extends keyof typeof DEFAULTS>(raw: Record<string, unknown> | undefined, key: K): number {
  const v = raw?.[key]
  return typeof v === 'number' ? v : DEFAULTS[key]
}

/** `cooldown_s` advanced to `now` (ms). */
export const cooldownNow = (s: LiveService, now: number) => Math.max(0, s.cooldown_s - Math.max(0, now - s.at) / 1000)

/** Seconds until it goes to sleep, or null when it won't (busy or requests queued, never sleeps, not awake). */
export function sleepsIn(s: LiveService, now: number): number | null {
  if (s.state !== 'ready' || s.in_flight > 0 || s.waiting > 0 || s.idle_timeout_s == null) return null
  return Math.max(0, s.idle_timeout_s - idleNow(s, now))
}

/** "command_failed, exit 1". */
export const errorLine = (e: NonNullable<ServiceView['last_error']>) =>
  `${e.kind}${e.exit_code != null ? `, exit ${e.exit_code}` : ''}`

export type ReasonCtx = {
  now: number
  /** When it entered its current state (ms), if seen. */
  since: number | null
  /** start_timeout_s from the config. */
  startTimeout: number
}

/** The line under the state label: "Serving 2", "Idle 4m", "Wakes on the next request", ... */
export function reason(s: LiveService, { now, since, startTimeout }: ReasonCtx): string {
  switch (s.state) {
    case 'ready':
      if (s.ready_assumed) return '*No readiness check, so assumed awake'
      return s.in_flight ? `Serving ${s.in_flight}` : `Idle ${dur(idleNow(s, now))}`
    case 'starting':
      return since != null ? `${dur((now - since) / 1000)} of ${dur(startTimeout)}` : `Up to ${dur(startTimeout)}`
    case 'stopping':
      return s.in_flight ? `Letting ${s.in_flight} finish` : 'Waiting for it to stop'
    case 'cold':
      return s.problems[0]?.message ?? 'Wakes on the next request'
    case 'failed':
      return s.last_error ? errorLine(s.last_error) : 'The last start failed'
    case 'unknown':
      return s.problems[0]?.message ?? s.last_observation?.detail ?? "Can't read its state"
    default:
      return 'Proxied only'
  }
}

/** How long it has been asleep: since the last stop that finished, if that's in the history. */
export function asleepFor(s: ServiceView, ops: readonly OperationRecord[], now: number): number | null {
  if (s.state !== 'cold') return null
  const stop = ops.find(o => o.kind === 'stop' && o.outcome === 'ok')
  const last = ops[0]
  if (!stop || last !== stop) return null // something since (a failed start) — no clean answer
  return Math.max(0, serverTime(now) / 1000 - (stop.started_at + stop.duration_s))
}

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
  observe: { ok: 'State checked', error: "Couldn't read state", cancelled: 'Check cancelled' },
} as const
const WHY = { request: 'A request came in', idle: 'Idle timeout', manual: 'From the dashboard' } as const

/** "Woke up" / "A request came in, took 6.8s". */
export function eventText(o: OperationRecord): { what: string; why: string } {
  const tail =
    o.outcome === 'ok' ? `took ${secs(o.duration_s)}`
      : o.outcome === 'cancelled' ? `after ${secs(o.duration_s)}`
        : o.error ? errorLine(o.error) : 'failed'
  return { what: WHAT[o.kind][o.outcome], why: `${WHY[o.trigger]}${o.force ? ', forced' : ''}, ${tail}` }
}

/** The newest successful start's duration. */
export const lastStart = (ops: readonly OperationRecord[]) => ops.find(o => o.kind === 'start' && o.outcome === 'ok')?.duration_s ?? null
