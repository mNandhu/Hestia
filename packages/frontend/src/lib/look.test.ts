import { describe, expect, it } from 'vitest'
import type { LiveService } from '../api/liveState'
import { asleepFor, reason } from './look'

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

describe('asleepFor', () => {
  const cold: LiveService = { ...starting, state: 'cold', state_age_s: 600, waiting: 0, current_operation: null }

  it("is the server's age of the cold state, advanced between updates", () => {
    expect(asleepFor(cold, cold.at)).toBe(600)
    expect(asleepFor(cold, cold.at + 4000)).toBe(604)
  })

  it('is nothing for any other state, or without an age', () => {
    expect(asleepFor({ ...cold, state: 'ready' }, cold.at)).toBeNull()
    expect(asleepFor({ ...cold, state_age_s: null }, cold.at)).toBeNull()
  })
})

describe('reason', () => {
  it('shows elapsed start time on the first snapshot and advances it between updates', () => {
    expect(reason(starting, { now: starting.at })).toBe('22s of 1m 30s')
    expect(reason(starting, { now: starting.at + 1500 })).toBe('24s of 1m 30s')
  })

  it('keeps the server age when the last timer tick was before the view arrived', () => {
    expect(reason(starting, { now: starting.at - 1000 })).toBe('22s of 1m 30s')
  })
})
