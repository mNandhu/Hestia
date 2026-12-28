import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/client'
import type { ConfigSnapshot } from '../api/queries'
import {
  canRemove, canSave, draftReducer, emptyDraft, placeIssues, prepareWrite, reject, view, withoutFieldIssue, withoutIssues,
  type Busy, type Context, type DraftAction, type DraftState,
} from './configDraft'
import { findField, serializeDefinition, type Field, type Issues } from './configModel'

const field = (key: string): Field => {
  const f = findField(key)
  if (!f) throw new Error(`no field ${key}`)
  return f
}

const snapshot = (revision: string, services: unknown, edit_level = 'exec'): ConfigSnapshot => {
  const view = { revision, running_revision: revision, edit_level, service_domain: null, proxy_port: 8080, tiers: {}, defaults: { driver: 'none', max_waiting: 100 }, services }
  return { ...view, raw: JSON.stringify(view) } as ConfigSnapshot
}

const services = { a: { upstream: 'http://a:1', timeouts: { read_s: 5 } }, b: { upstream: 'http://b:1' } }
const config = snapshot('r1', services)
const ctx = (selected: string | undefined, c: ConfigSnapshot = config): Context => ({ config: c, selected })
const idle: Busy = { live: true, pending: false, readFailed: false }

/** The write as it goes on the wire (numbers are kept as the server's literals, so compare their JSON). */
const sent = (prepared: ReturnType<typeof prepareWrite>) =>
  'write' in prepared
    ? { ...prepared.write, body: prepared.write.body && JSON.parse(serializeDefinition(prepared.write.body)) as unknown }
    : prepared

const run = (actions: DraftAction[], from: DraftState = emptyDraft) => actions.reduce(draftReducer, from)
const edit = (selected: string | undefined, key: string, value: string, c?: ConfigSnapshot): DraftAction =>
  ({ type: 'edit', ...ctx(selected, c), field: field(key), value })
const api = (status: number, kind: string, message: string, body: Record<string, unknown> = {}) =>
  new ApiError(status, kind, message, { kind, detail: message, ...body }, null)

describe('editing', () => {
  it('keeps only what differs from the saved definition, and drops the draft once nothing does', () => {
    let state = run([edit('a', 'max_waiting', '5')])
    expect(view(state, ctx('a')).dirty).toBe(true)
    expect(state.draft?.edits).toEqual({ max_waiting: '5' })
    state = run([edit('a', 'max_waiting', '100')], state) // the default is what is saved
    expect(state.draft).toBeNull()
    expect(view(state, ctx('a')).dirty).toBe(false)
  })

  it('shows the saved definition of the selected service and none for a new one', () => {
    expect(view(emptyDraft, ctx('a')).definition).toEqual(services.a)
    expect(view(emptyDraft, ctx(undefined)).definition).toEqual({})
    expect(view(emptyDraft, ctx('__proto__')).missing).toBe(true)
  })

  it('an edit clears that field’s local error and the page message, not others', () => {
    let state = run([{ type: 'localErrors', errors: { max_waiting: 'Enter a whole number.', upstream: 'x' } }])
    state = { ...state, message: 'Something failed' }
    state = run([edit('a', 'max_waiting', '7')], state)
    expect(state.localErrors).toEqual({ upstream: 'x' })
    expect(state.message).toBe('')
  })

  it('a new service is dirty once it has an id, even with no edits', () => {
    const state = run([{ type: 'editId', ...ctx(undefined), value: 'c' }])
    expect(view(state, ctx(undefined)).dirty).toBe(true)
    expect(view(run([{ type: 'editId', ...ctx(undefined), value: '' }], state), ctx(undefined)).dirty).toBe(false)
  })
})

describe('the driver rule', () => {
  const command = { upstream: 'http://a:1', driver: 'command', start: ['x'], stop: ['y'], max_waiting: 3 }
  const withDriver = snapshot('r1', { a: command })

  it('switching to none leaves the body without fields that need a driver', () => {
    const c = ctx('a', withDriver)
    let state = run([
      edit('a', 'max_waiting', '9', withDriver),
      edit('a', 'upstream', 'http://other:1', withDriver),
      { type: 'edit', ...c, field: field('driver'), value: 'none' },
    ])
    expect(state.draft?.edits).toEqual({ max_waiting: '9', upstream: 'http://other:1', driver: 'none' })
    expect(sent(prepareWrite(view(state, c), c))).toEqual({ id: 'a', revision: 'r1', body: { upstream: 'http://other:1', driver: 'none' } })
    // Back to the saved driver: the edit to max_waiting is still there and counts again.
    state = run([{ type: 'edit', ...c, field: field('driver'), value: 'command' }], state)
    expect(state.draft?.edits).toEqual({ max_waiting: '9', upstream: 'http://other:1' })
  })

  it('applies when the saved driver is already none: the stray edit goes, and with it the draft', () => {
    const state = run([edit('a', 'max_waiting', '9'), edit('a', 'driver', 'none')])
    expect(state.draft).toBeNull()
  })
})

describe('staleness and reload', () => {
  it('a 412 blocks saving until a reload, which keeps the edits on the new base', () => {
    const edited = run([edit('a', 'max_waiting', '5')])
    expect(canSave(view(edited, ctx('a')), ctx('a'), idle)).toBe(true)

    const stale = run([{ type: 'write' }, { type: 'rejected', rejection: reject(api(412, 'stale_revision', 'The config changed'), 'a') }], edited)
    const v = view(stale, ctx('a'))
    expect(v.needsReload).toBe(true)
    expect(stale.message).toBe('')
    expect(canSave(v, ctx('a'), idle)).toBe(false)
    expect(canRemove(v, ctx('a'), idle)).toBe(false)

    const fresh = snapshot('r2', { ...services, a: { ...services.a, health_path: '/x' } })
    const reloaded = run([{ type: 'reload', snapshot: fresh }], stale)
    const after = view(reloaded, ctx('a', fresh))
    expect(after.base.revision).toBe('r2')
    expect(reloaded.draft?.edits).toEqual({ max_waiting: '5' })
    expect(after.needsReload).toBe(false)
    expect(canSave(after, ctx('a', fresh), idle)).toBe(true)
    // The write is built on the reloaded definition and revision.
    expect(sent(prepareWrite(after, ctx('a', fresh)))).toEqual({
      id: 'a', revision: 'r2', body: { upstream: 'http://a:1', timeouts: { read_s: 5 }, health_path: '/x', max_waiting: 5 },
    })
  })

  it('a draft is stale when the latest read moved on, or the live stream names an unknown revision', () => {
    const state = run([edit('a', 'max_waiting', '5')])
    expect(view(state, ctx('a', snapshot('r2', services))).staleDraft).toBe(true)
    expect(view(state, ctx('a'), 'r9').staleDraft).toBe(true)
    expect(view(state, ctx('a'), 'r1').staleDraft).toBe(false) // the revision it was opened from
    expect(view(state, ctx('a'), null).staleDraft).toBe(false)
    expect(view(emptyDraft, ctx('a', snapshot('r2', services)), 'r9').needsReload).toBe(false) // nothing to lose
  })

  it('discarding the edits does not clear a stale marker', () => {
    const stale = run([edit('a', 'max_waiting', '5'), { type: 'rejected', rejection: reject(api(428, 'precondition_required', 'x'), 'a') }])
    expect(stale.message).toBe('The server requires a config revision. Reload and try again.')
    const discarded = run([{ type: 'discard' }], stale)
    expect(discarded.draft).toBeNull()
    expect(discarded.stale).toBe(true)
    expect(discarded.message).toBe('')
  })

  it('a save clears the draft, the marker and errors', () => {
    const state = run([edit('a', 'max_waiting', '5'), { type: 'rejected', rejection: reject(api(412, 'stale_revision', 'x'), 'a') }, { type: 'saved' }])
    expect(state).toEqual(emptyDraft)
  })
})

describe('what can be saved', () => {
  it('needs a connection, no write in flight and an edit level that allows it', () => {
    const state = run([edit('a', 'max_waiting', '5')])
    const v = view(state, ctx('a'))
    expect(canSave(v, ctx('a'), { ...idle, live: false })).toBe(false)
    expect(canSave(v, ctx('a'), { ...idle, pending: true })).toBe(false)
    expect(canSave(v, ctx('a'), { ...idle, readFailed: true })).toBe(false)
    const off = snapshot('r1', services, 'off')
    expect(canSave(view(state, ctx('a', off)), ctx('a', off), idle)).toBe(false)
  })

  it('adding needs the routing tier; removing too, and a missing service cannot be saved', () => {
    const tuning = snapshot('r1', services, 'tuning')
    const added = run([{ type: 'editId', ...ctx(undefined, tuning), value: 'c' }])
    expect(canSave(view(added, ctx(undefined, tuning)), ctx(undefined, tuning), idle)).toBe(false)
    expect(canRemove(view(emptyDraft, ctx('a', tuning)), ctx('a', tuning), idle)).toBe(false)
    expect(canRemove(view(emptyDraft, ctx('a')), ctx('a'), idle)).toBe(true)
    const gone = run([edit('nope', 'max_waiting', '5')])
    expect(canSave(view(gone, ctx('nope')), ctx('nope'), idle)).toBe(false)
  })

  it('leaves out edits to fields the edit level no longer allows', () => {
    const tuning = snapshot('r1', services, 'tuning')
    const c = ctx('a', tuning)
    const state = run([edit('a', 'max_waiting', '5', tuning), edit('a', 'upstream', 'http://z:1', tuning)])
    expect(sent(prepareWrite(view(state, c), c))).toEqual({
      id: 'a', revision: 'r1', body: { ...services.a, max_waiting: 5 },
    })
  })

  it('reports parse errors and bad or taken ids instead of a write', () => {
    const bad = run([edit('a', 'max_waiting', 'lots')])
    expect(prepareWrite(view(bad, ctx('a')), ctx('a'))).toEqual({ errors: { max_waiting: 'Enter a whole number.' } })

    const named = (value: string) => {
      const c = ctx(undefined)
      return prepareWrite(view(run([{ type: 'editId', ...c, value }]), c), c)
    }
    expect(named('Bad Id')).toMatchObject({ errors: { id: expect.stringContaining('lowercase') } })
    expect(named('b')).toEqual({ errors: { id: 'This service ID already exists.' } })
    expect(sent(named('c'))).toEqual({ id: 'c', revision: 'r1', body: {} })
  })
})

describe('rejections', () => {
  it('maps a 422 to field issues, dropping list indices', () => {
    const r = reject(api(422, 'invalid_config', 'invalid service definitions', {
      errors: { a: "service 'a': whatever the text says now" },
      issues: {
        a: [
          { loc: ['timeouts', 'read_s'], msg: 'Input should be greater than 0' },
          { loc: ['start', '1'], msg: 'Input should be a valid string' },
          { loc: ['start', '2'], msg: 'Input should be a valid string' },
        ],
      },
    }), 'a')
    expect(r.issues).toEqual({
      a: { fields: { 'timeouts.read_s': 'Input should be greater than 0', start: 'Input should be a valid string; Input should be a valid string' }, service: [] },
    })
    expect(r.focus).toBe(true)
    expect(r.stale).toBe(false)
    expect(r.message).toBe('')
  })

  it('keeps a `__proto__` service id as its own entry (JSON-parsed body)', () => {
    const body = JSON.parse('{"errors": {"__proto__": "service \'__proto__\': invalid id"}, "issues": {"__proto__": [{"loc": [], "msg": "invalid service id"}]}}')
    const r = reject(api(422, 'invalid_config', 'x', body), 'a')
    expect(Object.hasOwn(r.issues ?? {}, '__proto__')).toBe(true)
    expect(r.issues?.['__proto__'].service).toEqual(['invalid service id'])
  })

  it('does not depend on the wording of the flat message', () => {
    const body = (text: string) => ({ errors: { a: text }, issues: { a: [{ loc: ['max_waiting'], msg: 'must be >= 1' }] } })
    const one = reject(api(422, 'invalid_config', 'x', body("service 'a': max_waiting: must be >= 1")), 'a')
    const two = reject(api(422, 'invalid_config', 'x', body('something else entirely')), 'a')
    expect(one.issues).toEqual(two.issues)
    expect(one.issues?.a.fields).toEqual({ max_waiting: 'must be >= 1' })
  })

  it('shows unknown locations and model-level errors for the service, not on a field', () => {
    const r = reject(api(422, 'invalid_config', 'x', {
      issues: {
        a: [
          { loc: ['drvier'], msg: 'Extra inputs are not permitted' },
          { loc: [], msg: 'start only apply with a driver (driver is "none")' },
          { loc: ['timeouts'], msg: 'Input should be a valid dictionary' },
          { loc: ['env'], msg: 'env names not set in Hestia’s environment: X' },
        ],
      },
    }), 'a')
    expect(r.issues?.a.service).toEqual([
      'drvier: Extra inputs are not permitted',
      'start only apply with a driver (driver is "none")',
      'timeouts: Input should be a valid dictionary',
    ])
    expect(r.issues?.a.fields).toEqual({ env: 'env names not set in Hestia’s environment: X' })
  })

  it('points at the picker when the failing services are not the open one', () => {
    const r = reject(api(422, 'invalid_config', 'x', { issues: { b: [{ loc: ['upstream'], msg: 'bad' }] } }), 'a')
    expect(r.focus).toBe(false)
    expect(r.message).toBe('Fix the service definitions marked in the picker.')
    expect(Object.keys(r.issues ?? {})).toEqual(['b'])
  })

  it('falls back to the flat message as a service-level one, and to the banner when there is neither', () => {
    const flat = reject(api(422, 'invalid_config', 'x', { errors: { a: "service 'a': text" }, issues: {} }), 'a')
    expect(flat.issues).toEqual({ a: { fields: {}, service: ["service 'a': text"] } })
    const banner = reject(api(422, 'invalid_config', 'the file is not valid YAML', { errors: {}, issues: {} }), 'a')
    expect(banner).toMatchObject({ issues: {}, message: 'the file is not valid YAML', focus: false })
    const none = reject(api(422, 'invalid_config', 'plain'), 'a')
    expect(none).toMatchObject({ issues: null, message: 'plain' })
  })

  it('428 asks for a reload; 412 marks stale without a message', () => {
    expect(reject(api(428, 'precondition_required', 'send If-Match'), 'a')).toMatchObject({
      stale: true, message: 'The server requires a config revision. Reload and try again.',
    })
    expect(reject(api(412, 'stale_revision', 'changed'), 'a')).toMatchObject({ stale: true, message: '' })
  })

  it('403 edit_locked lists the locked fields', () => {
    const r = reject(api(403, 'edit_locked', 'HESTIA_CONFIG_EDITS=tuning doesn’t allow this change', { fields: ['a.upstream', 'a.start'] }), 'a')
    expect(r.message).toBe('HESTIA_CONFIG_EDITS=tuning doesn’t allow this change. Locked fields: a.upstream, a.start.')
    expect(r.stale).toBe(false)
    expect(reject(api(403, 'edit_locked', 'locked', { fields: [] }), 'a').message).toBe('locked')
  })

  it('shows other failures as their message', () => {
    expect(reject(api(409, 'service_busy', 'a is busy'), 'a').message).toBe('a is busy')
    expect(reject(new Error('Wait for Hestia to reconnect and try again.'), 'a').message).toBe('Wait for Hestia to reconnect and try again.')
    expect(reject('boom', 'a').message).toBe('Couldn’t update hestia.yml.')
  })

  it('a rejection sets the page message and stale marker on the draft', () => {
    const state = run([
      edit('a', 'max_waiting', '5'),
      { type: 'rejected', rejection: reject(api(403, 'edit_locked', 'no', { fields: ['a.upstream'] }), 'a') },
    ])
    expect(state.message).toBe('no. Locked fields: a.upstream.')
    expect(state.draft?.edits).toEqual({ max_waiting: '5' })
  })
})

describe('placing issues', () => {
  it('matches a field by its location without indices, joined with dots', () => {
    expect(placeIssues([{ loc: ['health_ok_status', '0'], msg: 'm' }]).fields).toEqual({ health_ok_status: 'm' })
    expect(placeIssues([{ loc: ['timeouts', 'connect_s'], msg: 'm' }]).fields).toEqual({ 'timeouts.connect_s': 'm' })
  })

  it('keeps a literal dotted key off the nested field', () => {
    const r = placeIssues([{ loc: ['timeouts.read_s'], msg: 'Extra inputs are not permitted' }])
    expect(r.fields).toEqual({})
    expect(r.service).toEqual(['timeouts.read_s: Extra inputs are not permitted'])
  })
})

describe('server issues held by the page', () => {
  const all: Record<string, Issues> = {
    a: { fields: { upstream: 'bad', max_waiting: 'low' }, service: ['x'] },
    b: { fields: {}, service: [] },
  }

  it('drops one field’s issue, leaving the rest, and returns the same object when nothing changes', () => {
    expect(withoutFieldIssue(all, 'a', 'upstream').a).toEqual({ fields: { max_waiting: 'low' }, service: ['x'] })
    expect(withoutFieldIssue(all, 'a', 'nope')).toBe(all)
    expect(withoutFieldIssue(all, 'zz', 'upstream')).toBe(all)
  })

  it('drops a service’s issues', () => {
    expect(Object.keys(withoutIssues(all, 'a'))).toEqual(['b'])
    expect(withoutIssues(all, 'zz')).toBe(all)
  })
})
