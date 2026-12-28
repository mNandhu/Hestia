import { describe, expect, it } from 'vitest'
import type { ConfigSnapshot } from '../api/queries'
import { buildDefinition, definitionForWrite, describeService, fieldValue, findField, isSet, needsDriver, notInForm, serializeDefinition, type Definition, type Field } from './configModel'

const field = (key: string) => {
  const f = findField(key)
  if (!f) throw new Error(`no field ${key}`)
  return f satisfies Field
}

/** `defaults` as `GET /api/v1/config` sends them (`registry.field_defaults`). */
const defaults: Definition = {
  driver: 'none', health_path: '/', idle_timeout_s: 900, start_timeout_s: 120, max_waiting: 100, command_timeout_s: 60,
  stopped_exit_codes: [3], env: [], ssh_agent: false, readiness: null, timeouts: { connect_s: 10, read_s: 600 },
}

/** A snapshot as `configSnapshot` builds it: the parsed view plus the raw text the numbers are read from. */
const snapshot = (raw: string): ConfigSnapshot => ({ ...JSON.parse(raw), raw })
const wire = (services: string) =>
  snapshot(`{"revision":"r1","running_revision":null,"edit_level":"exec","proxy_port":8080,"tiers":{},"defaults":{},"services":${services}}`)

describe('number literals survive a read-modify-write', () => {
  it('writes integers, floats and exponents exactly as the server sent them', () => {
    const raw = '{"idle":900,"timeout":1.0,"read":2.50,"big":1e3,"small":-0.5,"zero":0}'
    const def = definitionForWrite(wire(`{"a":${raw}}`), 'a')
    expect(serializeDefinition(def)).toBe(raw)
  })

  it('keeps integers beyond the safe range intact', () => {
    const raw = '{"n":12345678901234567890}'
    expect(serializeDefinition(definitionForWrite(wire(`{"a":${raw}}`), 'a'))).toBe(raw)
  })

  it('does not touch digits inside strings, including escaped quotes', () => {
    const raw = '{"upstream":"http://h:8080/v1","start":["run","--n","12","say \\"3.0\\" twice"],"n":3.0}'
    expect(serializeDefinition(definitionForWrite(wire(`{"a":${raw}}`), 'a'))).toBe(raw)
  })

  it('reads numbers nested in objects and lists', () => {
    const raw = '{"timeouts":{"read_s":600.0,"connect_s":10},"codes":[3,4.0]}'
    expect(serializeDefinition(definitionForWrite(wire(`{"a":${raw}}`), 'a'))).toBe(raw)
  })

  it('picks the service asked for, and an empty one for an unknown id (own keys only)', () => {
    const snap = wire('{"a":{"n":1},"b":{"n":2.0}}')
    expect(serializeDefinition(definitionForWrite(snap, 'b'))).toBe('{"n":2.0}')
    expect(serializeDefinition(definitionForWrite(snap, 'missing'))).toBe('{}')
    expect(serializeDefinition(definitionForWrite(snap, 'constructor'))).toBe('{}')
  })

  it('survives a service whose text contains the placeholder marker', () => {
    const raw = '{"note":"_number_5","n":5.0}'
    expect(serializeDefinition(definitionForWrite(wire(`{"a":${raw}}`), 'a'))).toBe(raw)
  })

  it('lets an edit replace a literal with a plain number', () => {
    const def = definitionForWrite(wire('{"a":{"idle_timeout_s":900.0,"max_waiting":100}}'), 'a')
    const { body, errors } = buildDefinition(def, { idle_timeout_s: '450' })
    expect(errors).toEqual({})
    expect(serializeDefinition(body)).toBe('{"idle_timeout_s":450,"max_waiting":100}')
  })
})

describe('parsing a field', () => {
  const build = (edits: Record<string, string>, base: Definition = {}) => buildDefinition(base, edits)

  it('reads numbers and whole numbers', () => {
    expect(build({ start_timeout_s: '12.5', max_waiting: '7' }).body).toEqual({ start_timeout_s: 12.5, max_waiting: 7 })
  })

  it.each([['', 'start_timeout_s'], ['abc', 'start_timeout_s'], ['Infinity', 'start_timeout_s'], ['  ', 'start_timeout_s']])(
    'rejects %j for %s', (value, key) => {
      expect(build({ [key]: value }).errors[key]).toBe('Enter a number.')
    },
  )

  it('rejects a fraction for a whole number', () => {
    expect(build({ max_waiting: '1.5' }).errors.max_waiting).toBe('Enter a whole number.')
    expect(build({ max_waiting: '9007199254740993' }).errors.max_waiting).toBe('Enter a whole number.')
  })

  it('writes an empty nullable field as null, or drops the key for an `unset` one', () => {
    expect(build({ idle_timeout_s: '' }).body).toEqual({ idle_timeout_s: null })
    expect(build({ health_ok_status: '' }, { health_ok_status: [200] }).body).toEqual({})
    expect(build({ readiness: '' }, { readiness: 'tcp' }).body).toEqual({})
  })

  it('reads lists and says what is wrong with them', () => {
    expect(build({ start: '["systemctl", "start", "x"]' }).body).toEqual({ start: ['systemctl', 'start', 'x'] })
    expect(build({ start: 'ssh gpu-box "cd app && ./run.sh"' }).body).toEqual({ start: ['ssh', 'gpu-box', 'cd app && ./run.sh'] })
    expect(build({ start: 'ssh "x' }).errors.start).toBe('Unclosed " quote.')
    expect(build({ start: '  ' }).errors.start).toBe('Enter a command.')
    expect(build({ start: 'a ""' }).errors.start).toBe('Empty arguments are not allowed.')
    expect(build({ stopped_exit_codes: '1, 3 4' }).body).toEqual({ stopped_exit_codes: [1, 3, 4] })
    expect(build({ stopped_exit_codes: '[3]' }).body).toEqual({ stopped_exit_codes: [3] })
    for (const bad of ['3.5', '', 'x']) {
      expect(build({ stopped_exit_codes: bad }).errors.stopped_exit_codes).toBe('Enter whole numbers, separated by commas.')
    }
    expect(build({ env: 'TOKEN, PATH' }).body).toEqual({ env: ['TOKEN', 'PATH'] })
    expect(build({ env: '' }).body).toEqual({ env: [] })
    expect(build({ env: '1BAD' }).errors.env).toMatch(/variable names/)
    expect(build({ env: 'TOKEN=secret' }).errors.env).toMatch(/variable names/)
  })

  it('writes dotted fields into their parent, keeping its siblings', () => {
    const { body } = build({ 'timeouts.read_s': '30' }, { timeouts: { connect_s: 10 } })
    expect(body).toEqual({ timeouts: { connect_s: 10, read_s: 30 } })
  })

  it('drops the lifecycle fields when the driver is switched to none', () => {
    const { body } = build({ driver: 'none' }, { driver: 'command', start: ['x'], idle_timeout_s: 60, upstream: 'http://u' })
    expect(body).toEqual({ driver: 'none', upstream: 'http://u' })
  })

  it('keeps env and the SSH agent for a tunnel when the driver is switched to none', () => {
    const base = { driver: 'command', start: ['x'], env: ['TOKEN'], ssh_agent: true, tunnel: ['ssh', '-N'], upstream: 'http://localhost:1' }
    const { body } = build({ driver: 'none' }, base)
    expect(body).toEqual({ driver: 'none', env: ['TOKEN'], ssh_agent: true, tunnel: ['ssh', '-N'], upstream: 'http://localhost:1' })
  })

  it('offers a log command, env and the agent without a driver', () => {
    const base = { upstream: 'http://a', logs: ['x'] }
    expect(needsDriver(findField('logs'), 'none', { upstream: 'http://a' })).toBe(false)
    expect(needsDriver(findField('env'), 'none', base)).toBe(false)
    expect(needsDriver(findField('env'), 'none', { upstream: 'http://a' })).toBe(true)
    expect(buildDefinition(base, { logs: 'ssh box "tail -n 500 app.log"' }).body.logs).toEqual(['ssh', 'box', 'tail -n 500 app.log'])
    expect(buildDefinition(base, { logs: '' }).body).toEqual({ upstream: 'http://a' })
  })

  it('leaves out edits to fields it is told are locked', () => {
    const { body } = buildDefinition({}, { upstream: 'http://u', max_waiting: '5' }, f => f.key !== 'upstream')
    expect(body).toEqual({ max_waiting: 5 })
  })
})

describe('formatting a field', () => {
  it('shows what is set, the server’s default when it is absent, and empty for a null that means "never"', () => {
    expect(fieldValue({ idle_timeout_s: 60 }, field('idle_timeout_s'), defaults)).toBe('60')
    expect(fieldValue({}, field('idle_timeout_s'), defaults)).toBe('900')
    expect(fieldValue({ idle_timeout_s: null }, field('idle_timeout_s'), defaults)).toBe('')
  })

  it('shows an empty health path as /, and lists as text', () => {
    expect(fieldValue({ health_path: '' }, field('health_path'), defaults)).toBe('/')
    expect(fieldValue({ stopped_exit_codes: [3, 4] }, field('stopped_exit_codes'), defaults)).toBe('3, 4')
    expect(fieldValue({ start: ['a', 'b'] }, field('start'), defaults)).toBe('a b')
  })

  it('reads dotted fields from their parent', () => {
    expect(fieldValue({ timeouts: { read_s: 5 } }, field('timeouts.read_s'), defaults)).toBe('5')
    expect(fieldValue({}, field('timeouts.read_s'), defaults)).toBe('600')
  })

  it('round-trips: formatting a value then parsing it gives the same definition', () => {
    const base: Definition = { start: ['sh', '-c', 'a "$B"'], env: ['TOKEN'], idle_timeout_s: 120, max_waiting: 3, stopped_exit_codes: [3], timeouts: { read_s: 9 } }
    const edits = Object.fromEntries(['start', 'env', 'idle_timeout_s', 'max_waiting', 'stopped_exit_codes', 'timeouts.read_s'].map(k => [k, fieldValue(base, field(k), defaults)]))
    expect(buildDefinition({}, edits).body).toEqual(base)
  })
})

describe('the summary', () => {
  const describe_ = (definition: Definition) => describeService(f => fieldValue(definition, f, defaults), String(definition.driver ?? 'none'))

  it('says what the settings add up to', () => {
    expect(describe_({})).toBeNull()
    expect(describe_({ driver: 'command' }))
      .toBe('The service starts on request, with a timeout of 2 minutes. It stops after 15 minutes without requests.')
    expect(describe_({ driver: 'command', start_timeout_s: 300, idle_command: ['x'], idle_command_after_s: 900, idle_timeout_s: 1800 }))
      .toBe('The service starts on request, with a timeout of 5 minutes. The idle command runs after 15 minutes without requests, and the service stops after 30 minutes.')
    expect(describe_({ driver: 'command', idle_timeout_s: null })).toMatch(/Automatic stop is disabled\.$/)
  })

  it('leaves out what is not a valid duration yet', () => {
    const value = (f: Field) => ['idle_timeout_s', 'start_timeout_s'].includes(f.key) ? 'abc' : fieldValue({}, f, defaults)
    expect(describeService(value, 'command')).toBe('The service starts on request.')
  })

  it('knows what differs from the defaults and what the form can’t show', () => {
    expect(isSet(field('stopped_exit_codes'), '3', defaults)).toBe(false)
    expect(isSet(field('stopped_exit_codes'), '1', defaults)).toBe(true)
    expect(notInForm({ upstream: 'http://u', timeouts: { read_s: 1 }, tunnel: ['ssh'], tls_ca: null, rewrite_origin: true })).toEqual(['tunnel', 'rewrite_origin'])
  })
})

describe('drivers', () => {
  const command: Definition = { upstream: 'http://a', driver: 'command', start: ['a'], stop: ['b'], stopped_exit_codes: [1], idle_timeout_s: 60, wake_on_lan: { mac: 'x' } }

  it('writes only what applies to the new driver', () => {
    const { body, errors } = buildDefinition(command, { driver: 'docker', container: 'web', start: 'typed before' })
    expect(errors).toEqual({})
    expect(body).toEqual({ upstream: 'http://a', driver: 'docker', container: 'web', idle_timeout_s: 60, wake_on_lan: { mac: 'x' } })
    expect(buildDefinition(command, { driver: 'process', run: 'srv --port 1' }).body)
      .toEqual({ upstream: 'http://a', driver: 'process', run: ['srv', '--port', '1'], idle_timeout_s: 60 })
  })

  it('keeps settings of an http service it has no control for', () => {
    const http: Definition = { upstream: 'http://a', driver: 'http', start_request: { url: 'http://x' }, stop_request: { url: 'http://y' } }
    expect(buildDefinition(http, { idle_timeout_s: '30' }).body).toEqual({ ...http, idle_timeout_s: 30 })
    expect(notInForm(http)).toEqual(['start_request', 'stop_request'])
  })
})

describe('nodes', () => {
  it('writes a list of machine names and the way to choose one', () => {
    const { body, errors } = buildDefinition({ driver: 'command' }, { nodes: 'node1, node2', ask_node: 'true' })
    expect(errors).toEqual({})
    expect(body).toMatchObject({ nodes: ['node1', 'node2'], ask_node: true })
    expect(buildDefinition({ driver: 'command' }, { ask_node: 'false' }).body.ask_node).toBe(false)
  })

  it('refuses what could be read as an option', () => {
    expect(Object.keys(buildDefinition({ driver: 'command' }, { nodes: '-oProxyCommand=x' }).errors)).toEqual(['nodes'])
  })
})
