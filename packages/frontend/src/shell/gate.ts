import { ApiError } from '../api/client'
import { setupError } from '../api/session'

type Read = { isPending: boolean; data: unknown; error: Error | null }

/** What the auth gate shows for the session read:
 * - `wait`: the first read is still running (the boot screen covers it);
 * - `app`: signed in (a *refetch* that fails keeps the data it had and only sets `error`: the app stays up);
 * - `login`: the server said so (`data === null`, a 401), and only then;
 * - `setup`: the very first read answered `auth_not_configured`;
 * - `failed`: the first read failed any other way (no network, a 500): the session is unknown, so neither
 *   the app nor the login form is right: show the failure and let the user retry. */
export type Gate =
  | { show: 'wait' | 'app' | 'login' }
  | { show: 'setup'; error: ApiError }
  | { show: 'failed'; error: Error }

export function gate(s: Read): Gate {
  if (s.isPending) return { show: 'wait' }
  if (s.data === null) return { show: 'login' }
  if (s.data !== undefined) return { show: 'app' }
  const setup = setupError(s)
  if (setup) return { show: 'setup', error: setup }
  return { show: 'failed', error: s.error ?? new Error('The session could not be read.') }
}

/** A failed session read, for people. */
export const failureText = (e: Error): string =>
  e instanceof ApiError ? `${e.kind}: ${e.message}` : e instanceof TypeError ? "Couldn't reach Hestia." : e.message
