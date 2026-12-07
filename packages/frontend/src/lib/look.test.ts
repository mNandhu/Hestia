import { describe, expect, it } from 'vitest'
import type { LiveService } from '../api/liveState'
import { listed, labelFor } from '../components/useControl'
import { asleepFor, reason } from './look'
import { stateLabel } from './state'

const starting: LiveService = {
  id: 'svc',
  upstream: 'http://svc.test',
  health_path: null,
  port: null,
  driver: 'command',
  state: 'starting',
  state_age_s: 22.3,
  in_flight: 0,
  open_sockets: 0,
  draining: null,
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

describe('reason while a stop waits', () => {
  const stopping: LiveService = { ...starting, state: 'stopping', waiting: 0, current_operation: 'stop', draining: 'stop' }

  it('counts open sockets apart from requests', () => {
    expect(reason({ ...stopping, in_flight: 2, open_sockets: 2 }, { now: 0 })).toBe('2 sockets open')
    expect(reason({ ...stopping, in_flight: 3, open_sockets: 1 }, { now: 0 })).toBe('1 socket open, 2 requests in flight')
    expect(reason({ ...stopping, in_flight: 1, open_sockets: 0 }, { now: 0 })).toBe('Letting 1 finish')
  })

  it('labels the state by what it waits for', () => {
    expect(stateLabel({ ...stopping, in_flight: 2, open_sockets: 1 })).toBe('Waiting for sockets to close')
    expect(stateLabel({ ...stopping, in_flight: 1 })).toBe('Waiting for requests to finish')
    expect(stateLabel({ ...stopping, draining: null })).toBe('Going to sleep')
  })

  it("turns the waiting action's button into the override", () => {
    expect(labelFor(stopping, 'stop')).toBe('Stop now')
    expect(labelFor(stopping, 'restart')).toBe('Restart')
    expect(labelFor({ ...stopping, draining: 'restart' }, 'restart')).toBe('Restart now')
    expect(labelFor({ ...stopping, draining: null }, 'stop')).toBe('Stop')
  })

  it('lists counts in plain English', () => {
    expect(listed(['a', 0, 'b', 'c'])).toBe('a, b and c')
    expect(listed([0, 'a', ''])).toBe('a')
  })

  it('reads as stopping once the wait is over', () => {
    expect(reason({ ...stopping, draining: null }, { now: 0 })).toBe('Waiting for it to stop')
  })
})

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
