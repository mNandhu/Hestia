import { describe, expect, it } from 'vitest'
import type { LiveService } from '../api/live'
import { reason } from './look'

const starting: LiveService = {
  id: 'svc',
  upstream: 'http://svc.test',
  health_path: null,
  driver: 'command',
  state: 'starting',
  state_age_s: 22.3,
  in_flight: 0,
  waiting: 1,
  idle_s: 0,
  idle_timeout_s: null,
  start_timeout_s: 90,
  max_waiting: 7,
  readiness: 'command',
  ready_assumed: false,
  last_observation: null,
  last_error: null,
  cooldown_s: 0,
  current_operation: 'start',
  problems: [],
  at: 30_000,
}

describe('reason', () => {
  it('shows elapsed start time on the first snapshot and advances it between updates', () => {
    expect(reason(starting, { now: starting.at })).toBe('22s of 1m 30s')
    expect(reason(starting, { now: starting.at + 1500 })).toBe('24s of 1m 30s')
  })

  it('keeps the server age when the last timer tick was before the view arrived', () => {
    expect(reason(starting, { now: starting.at - 1000 })).toBe('22s of 1m 30s')
  })
})
