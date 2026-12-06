import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/client'
import { failureText, gate } from './gate'

const unconfigured = new ApiError(503, 'auth_not_configured', 'No API key is set.', {}, null)
const outage = new ApiError(503, 'http_503', 'Service Unavailable', {}, null)
const session = { authenticated: true }

describe('the auth gate', () => {
  it('waits for the first read', () => {
    expect(gate({ isPending: true, data: undefined, error: null }).show).toBe('wait')
  })

  it('shows the app when signed in, even if a later refetch failed', () => {
    expect(gate({ isPending: false, data: session, error: null }).show).toBe('app')
    expect(gate({ isPending: false, data: session, error: new TypeError('Failed to fetch') }).show).toBe('app')
  })

  it('sends to login only when the server said signed out (data === null)', () => {
    expect(gate({ isPending: false, data: null, error: null }).show).toBe('login')
    expect(gate({ isPending: false, data: null, error: outage }).show).toBe('login') // a failing refetch keeps "signed out"
  })

  it('does not send to login when the first read failed: a retryable error', () => {
    for (const error of [new TypeError('Failed to fetch'), new ApiError(500, 'http_500', 'x', {}, null), outage]) {
      expect(gate({ isPending: false, data: undefined, error })).toEqual({ show: 'failed', error })
    }
  })

  it('shows setup instructions only for `auth_not_configured`', () => {
    expect(gate({ isPending: false, data: undefined, error: unconfigured })).toEqual({ show: 'setup', error: unconfigured })
    expect(gate({ isPending: false, data: undefined, error: outage }).show).toBe('failed')
  })
})

describe('failureText', () => {
  it('names the API error, or says the network failed', () => {
    expect(failureText(outage)).toBe('http_503: Service Unavailable')
    expect(failureText(new TypeError('Failed to fetch'))).toBe("Couldn't reach Hestia.")
  })
})
