import { describe, expect, it } from 'vitest'
import type { ConfigSnapshot } from '../api/queries'
import { buildDefinition, definitionForWrite, fieldValue, sections, serializeDefinition, type Definition, type Field } from './configModel'

const field = (key: string) => {
  const f = sections.flatMap(s => s.fields).find(x => x.key === key)
  if (!f) throw new Error(`no field ${key}`)
  return f satisfies Field
}

/** A snapshot as `configSnapshot` builds it: the parsed view plus the raw text the numbers are read from. */
const snapshot = (raw: string): ConfigSnapshot => ({ ...JSON.parse(raw), raw })
const wire = (services: string) =>
  snapshot(`{"revision":"r1","running_revision":null,"edit_level":"exec","proxy_port":8080,"tiers":{},"services":${services}}`)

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
    expect(build({ start: 'systemctl' }).errors.start).toBe('Enter a valid JSON list.')
    expect(build({ start: '{}' }).errors.start).toBe('Enter a JSON list.')
    expect(build({ start: '[1]' }).errors.start).toBe('Enter each argument as a quoted string.')
    expect(build({ stopped_exit_codes: '[3.5]' }).errors.stopped_exit_codes).toBe('Enter a list of whole numbers.')
    expect(build({ env: '["1BAD"]' }).errors.env).toMatch(/variable names/)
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

  it('leaves out edits to fields it is told are locked', () => {
    const { body } = buildDefinition({}, { upstream: 'http://u', max_waiting: '5' }, f => f.key !== 'upstream')
    expect(body).toEqual({ max_waiting: 5 })
  })
})

describe('formatting a field', () => {
  it('shows what is set, the fallback when it is absent, and empty for a null that means "never"', () => {
    expect(fieldValue({ idle_timeout_s: 60 }, field('idle_timeout_s'))).toBe('60')
    expect(fieldValue({}, field('idle_timeout_s'))).toBe('900')
    expect(fieldValue({ idle_timeout_s: null }, field('idle_timeout_s'))).toBe('')
  })

  it('shows an empty health path as /, and lists as JSON', () => {
    expect(fieldValue({ health_path: '' }, field('health_path'))).toBe('/')
    expect(fieldValue({ stopped_exit_codes: [3, 4] }, field('stopped_exit_codes'))).toBe('[3,4]')
    expect(fieldValue({ start: ['a', 'b'] }, field('start'))).toBe('[\n  "a",\n  "b"\n]')
  })

  it('reads dotted fields from their parent', () => {
    expect(fieldValue({ timeouts: { read_s: 5 } }, field('timeouts.read_s'))).toBe('5')
    expect(fieldValue({}, field('timeouts.read_s'))).toBe('600')
  })

  it('round-trips: formatting a value then parsing it gives the same definition', () => {
    const base: Definition = { idle_timeout_s: 120, max_waiting: 3, stopped_exit_codes: [3], timeouts: { read_s: 9 } }
    const edits = Object.fromEntries(['idle_timeout_s', 'max_waiting', 'stopped_exit_codes', 'timeouts.read_s'].map(k => [k, fieldValue(base, field(k))]))
    expect(buildDefinition({}, edits).body).toEqual(base)
  })
})
