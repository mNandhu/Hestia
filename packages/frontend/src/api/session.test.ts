import { afterEach, describe, expect, it, vi } from 'vitest'

// Node's `Request` wants an absolute URL; the browser resolves `/api/...` against the page. Runs before the
// imports below, since openapi-fetch takes `Request` when the client is created.
vi.hoisted(() => {
  const Native = globalThis.Request
  globalThis.Request = class extends Native {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(typeof input === 'string' ? new URL(input, 'http://hestia.test') : input, init)
    }
  }
})

import { ApiError } from './client'
import { healthQuery } from './queries'
import { endSession, endsSession, keys, queryClient, sessionEpoch, sessionGuard } from './query'
import { sessionQuery, setupError } from './session'

const unconfigured = new ApiError(503, 'auth_not_configured', 'No API key is set.', {}, null)

describe('setupError', () => {
  it('is the 503 answering the very first session read', () => {
    expect(setupError({ data: undefined, error: unconfigured })).toBe(unconfigured)
  })

  it('is not set once a session read has landed: a failing refetch keeps the app up', () => {
    const blip = new ApiError(503, 'unavailable', 'Service Unavailable', {}, null)
    expect(setupError({ data: { authenticated: true } as never, error: blip })).toBeNull() // signed in
    expect(setupError({ data: null, error: blip })).toBeNull() // signed out
  })

  it('is not set for a 503 that is not `auth_not_configured` (a proxy, an outage)', () => {
    expect(setupError({ data: undefined, error: new ApiError(503, 'http_503', 'Service Unavailable', {}, null) })).toBeNull()
  })

  it('is not set for other failures or no failure', () => {
    expect(setupError({ data: undefined, error: new ApiError(500, 'http_500', 'x', {}, null) })).toBeNull()
    expect(setupError({ data: undefined, error: new TypeError('Failed to fetch') })).toBeNull()
    expect(setupError({ data: undefined, error: null })).toBeNull()
  })
})

describe('ending a session', () => {
  afterEach(() => {
    queryClient.clear()
  })

  const run = (key: readonly unknown[]) => {
    const m = queryClient.getMutationCache().build(queryClient, { mutationKey: key, mutationFn: () => new Promise<void>(() => {}) })
    void m.execute(undefined)
    return m
  }
  const pending = (key: readonly unknown[]) => queryClient.getMutationCache().findAll({ mutationKey: key, status: 'pending' })

  it('moves the epoch on, so what began earlier can tell it is not this session\'s', () => {
    const before = sessionEpoch()
    endSession()
    expect(sessionEpoch()).toBe(before + 1)
    endSession()
    expect(sessionEpoch()).toBe(before + 2)
  })

  it('forgets running start/stop calls, but not other mutations', () => {
    run(keys.control)
    run(['logout'])
    expect(pending(keys.control)).toHaveLength(1)
    endSession()
    expect(pending(keys.control)).toHaveLength(0)
    expect(pending(['logout'])).toHaveLength(1)
  })

  it('drops protected queries and marks the session signed out', () => {
    queryClient.setQueryData(keys.session, { authenticated: true })
    queryClient.setQueryData(keys.services, [])
    endSession()
    expect(queryClient.getQueryData(keys.session)).toBeNull()
    expect(queryClient.getQueryData(keys.services)).toBeUndefined()
  })
})

const url = (path: string) => `http://hestia.test${path}`
const json = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

/** A request as `api` would make it: `onRequest` has seen it (and noted its epoch). */
function sent(path: string, signal?: AbortSignal) {
  const request = new Request(url(path), { signal })
  void sessionGuard.onRequest!({ request } as never)
  return request
}

describe('a 401 and the session it belongs to', () => {
  afterEach(() => {
    queryClient.clear()
  })

  it('ends the session when it answers a request of the current one', () => {
    const request = sent('/api/v1/services/a/start')
    expect(endsSession(request, json(401))).toBe(true)
    queryClient.setQueryData(keys.session, { authenticated: true })
    void sessionGuard.onResponse!({ request, response: json(401) } as never)
    expect(queryClient.getQueryData(keys.session)).toBeNull()
  })

  it('does not, when the request began in a session that has ended since (sign out, sign in, then the old 401)', () => {
    const old = sent('/api/v1/services/a/start')
    endSession() // signed out
    queryClient.setQueryData(keys.session, { authenticated: true }) // signed in again
    queryClient.setQueryData(keys.services, [])
    expect(endsSession(old, json(401))).toBe(false)
    void sessionGuard.onResponse!({ request: old, response: json(401) } as never)
    expect(queryClient.getQueryData(keys.session)).toEqual({ authenticated: true })
    expect(queryClient.getQueryData(keys.services)).toEqual([])
    // ...while the new session's own requests still end it.
    expect(endsSession(sent('/api/v1/services/a/start'), json(401))).toBe(true)
  })

  it('does not for the session endpoint (a wrong key, the session read), another status, or a cancelled request', () => {
    expect(endsSession(sent('/api/v1/session'), json(401))).toBe(false)
    expect(endsSession(sent('/api/v1/services'), json(403))).toBe(false)
    const c = new AbortController()
    const request = sent('/api/v1/services', c.signal)
    c.abort()
    expect(endsSession(request, json(401))).toBe(false)
  })

  it('does not for a request nobody noted (it never went through `api`)', () => {
    expect(endsSession(new Request(url('/api/v1/services')), json(401))).toBe(false)
  })
})

describe('reading the session', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    queryClient.clear()
  })

  /** A `fetch` whose answers the test hands out: `answer(i, response)`. It ignores the abort signal, like a
   * response that was already on its way when the read was cancelled. */
  function slowFetch() {
    const waiting: ((r: Response) => void)[] = []
    vi.stubGlobal('fetch', () => new Promise<Response>(resolve => waiting.push(resolve)))
    return (i: number, r: Response) => waiting[i]!(r)
  }
  const settle = () => new Promise(r => setTimeout(r, 0))

  it('a read from before sign-out that comes back 200 cannot sign the user back in', async () => {
    const answer = slowFetch()
    queryClient.setQueryData(keys.session, { authenticated: true })
    const read = queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })
    read.catch(() => {})
    await settle()
    endSession()
    answer(0, json(200, { authenticated: true }))
    await settle()
    expect(queryClient.getQueryData(keys.session)).toBeNull()
  })

  it('a cancelled read from before sign-in that comes back 401 leaves the new session\'s queries alone', async () => {
    const answer = slowFetch()
    const read = queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })
    read.catch(() => {})
    await settle()
    // The login: cancel the stale read, then the new session fills its queries.
    await queryClient.cancelQueries({ queryKey: keys.session })
    queryClient.setQueryData(keys.session, { authenticated: true })
    queryClient.setQueryData(keys.services, [{ id: 'a' }])
    const before = sessionEpoch()
    answer(0, json(401))
    await settle()
    expect(sessionEpoch()).toBe(before)
    expect(queryClient.getQueryData(keys.services)).toEqual([{ id: 'a' }])
    expect(queryClient.getQueryData(keys.session)).toEqual({ authenticated: true })
  })

  it('a read answered 401 in its own session still drops what was cached and says signed out', async () => {
    const answer = slowFetch()
    queryClient.setQueryData(keys.services, [{ id: 'a' }])
    const read = queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })
    await settle()
    answer(0, json(401))
    await expect(read).resolves.toBeNull()
    expect(queryClient.getQueryData(keys.services)).toBeUndefined()
  })

  it('a read that fails leaves the data undefined (not signed out)', async () => {
    const answer = slowFetch()
    const read = queryClient.fetchQuery({ ...sessionQuery, retry: false })
    await settle()
    answer(0, json(500, { kind: 'boom' }))
    await expect(read).rejects.toBeInstanceOf(ApiError)
    expect(queryClient.getQueryData(keys.session)).toBeUndefined()
  })
})

describe('reading the session: answers that are not a session', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    queryClient.clear()
  })

  it('a success without a session body (204) fails the read instead of signing out', async () => {
    vi.stubGlobal('fetch', async () => new Response(null, { status: 204 }))
    await expect(queryClient.fetchQuery({ ...sessionQuery, retry: false })).rejects.toThrow()
    expect(queryClient.getQueryData(keys.session)).toBeUndefined()
  })

  it('runs offline instead of pausing, so a failed first read can show its retry screen', () => {
    expect(sessionQuery.networkMode).toBe('always')
  })
})

describe('the health probe', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    queryClient.clear()
  })

  it('carries the query\'s abort signal, so cancelling (or leaving the page) aborts the request', async () => {
    let signal: AbortSignal | undefined
    vi.stubGlobal('fetch', (r: Request) => {
      signal = r.signal
      return new Promise<Response>(() => {})
    })
    const probe = queryClient.fetchQuery(healthQuery('a'))
    probe.catch(() => {})
    await new Promise(r => setTimeout(r, 0))
    expect(signal?.aborted).toBe(false)
    await queryClient.cancelQueries({ queryKey: keys.health('a') })
    expect(signal?.aborted).toBe(true)
  })

  it('runs offline instead of waiting for the network', () => {
    expect(healthQuery('a').networkMode).toBe('always')
  })
})
