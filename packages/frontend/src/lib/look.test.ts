import { describe, expect, it } from 'vitest'
import { received, serving, type LiveService } from '../api/liveState'
import { listed, labelFor } from '../components/useControl'
import { asleepFor, idleCommand, reason, sleepsIn } from './look'
import { canHold, stateLabel } from './state'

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
  idle_command: null,
  start_timeout_s: 90,
  usual_start_s: null,
  max_waiting: 7,
  readiness: 'command',
  ready_assumed: false,
  last_observation: null,
  last_error: null,
  cooldown_s: 0,
  current_operation: 'start',
  problems: [],
  held: false,
  tunnel: null,
  has_logs: false,
  automatic: null,
  choice_reason: null,
  nodes: [],
  node: null,
  node_locked: false,
  arguments: [],
  arguments_locked: false,
  at: 30_000,
  served: 0,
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

  it('measures against the usual start once there is one', () => {
    expect(reason({ ...starting, usual_start_s: 120 }, { now: starting.at })).toBe('22s, usually 2m')
    expect(reason({ ...starting, usual_start_s: 0.2 }, { now: starting.at })).toBe('22s, usually 1s')
  })

  it('keeps the server age when the last timer tick was before the view arrived', () => {
    expect(reason(starting, { now: starting.at - 1000 })).toBe('22s of 1m 30s')
  })
})

describe('a service that is kept off', () => {
  const cold: LiveService = { ...starting, state: 'cold', waiting: 0, current_operation: null, held: true }

  it('reads as kept off once it is down', () => {
    expect(stateLabel(cold)).toBe('Kept off')
    expect(reason(cold, { now: 0 })).toBe('Requests do not start it')
    expect(stateLabel({ ...cold, held: false })).toBe('Asleep')
  })

  it('can be kept off when up or asleep, not while stopping or not managed', () => {
    const free = { ...cold, held: false }
    expect(canHold(free)).toBe(true)
    expect(canHold({ ...free, state: 'ready' })).toBe(true)
    expect(canHold({ ...free, state: 'starting' })).toBe(true)
    expect(canHold({ ...free, state: 'stopping' })).toBe(false)
    expect(canHold({ ...free, driver: 'none', state: null })).toBe(false)
    expect(canHold(cold)).toBe(false)
  })
})

describe('a tunnel', () => {
  const cold: LiveService = { ...starting, state: 'cold', waiting: 0, current_operation: null }
  const tunnel = { up: false, age_s: 3, last_error: 'exit 255' }

  it('shows when it is down, and not while it first connects', () => {
    expect(reason({ ...cold, tunnel }, { now: 0 })).toBe('Tunnel down: exit 255')
    expect(reason({ ...cold, tunnel: { ...tunnel, last_error: null } }, { now: 0 })).toBe('Wakes on the next request')
    expect(reason({ ...cold, tunnel: { up: true, age_s: 3, last_error: null } }, { now: 0 })).toBe('Wakes on the next request')
  })
})

describe('the idle command', () => {
  const idle: LiveService = {
    ...starting, state: 'ready', waiting: 0, current_operation: null, at: 0,
    idle_s: 554, idle_timeout_s: 1800, idle_command: { after_s: 900, state: 'waiting' },
  }

  it('counts down, then tells how it went', () => {
    expect(idleCommand(idle, 0)).toBe('Idle command in 5m 46s')
    expect(idleCommand(idle, 46_000)).toBe('Idle command in 5m')
    expect(idleCommand({ ...idle, idle_command: { after_s: 900, state: 'done' } }, 0)).toBe('Idle command completed')
    expect(idleCommand({ ...idle, idle_command: { after_s: 900, state: 'failed' } }, 0)).toBe('Idle command failed')
  })

  it('is left out while the service is in use or down', () => {
    expect(idleCommand({ ...idle, in_flight: 1 }, 0)).toBeNull()
    expect(idleCommand({ ...idle, state: 'cold' }, 0)).toBeNull()
    expect(idleCommand({ ...idle, idle_command: null }, 0)).toBeNull()
  })
})

describe('serving', () => {
  const { at: _at, served: _served, ...view } = starting
  const idle = { ...view, state: 'ready' as const, waiting: 0, current_operation: null, idle_timeout_s: 1800 }
  const busy = { ...idle, in_flight: 1 }

  it('stays steady while a client polls with short requests', () => {
    let s = received(busy, 0)
    for (let at = 0; at < 5000; at += 280) {
      s = received(busy, at, s)
      expect(reason(s, { now: at })).toBe('Serving 1')
      s = received(idle, at + 70, s)
      expect(reason(s, { now: at + 70 })).toBe('Serving 1')
      expect(sleepsIn(s, at + 279)).toBeNull()
    }
  })

  it('gives way to the idle count, which includes the held seconds', () => {
    const s = received(idle, 70, received(busy, 0))
    expect(reason(s, { now: 2000 })).toBe('Serving 1')
    expect(reason(s, { now: 2070 })).toBe('Idle 2s')
    expect(sleepsIn(s, 2070)).toBe(1798)
    // A later update without a request doesn't bring the old count back.
    expect(serving(received(idle, 60_000, s), 60_000)).toBe(0)
  })

  it('shows nothing that was not seen, and nothing once the service leaves ready', () => {
    expect(reason(received(idle, 0), { now: 0 })).toBe('Idle 0s')
    expect(serving(received({ ...idle, state: 'cold' }, 70, received(busy, 0)), 70)).toBe(0)
  })
})
