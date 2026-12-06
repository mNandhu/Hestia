import { queryOptions, useMutation, useQuery } from '@tanstack/react-query'
import { useCallback, useRef, useState } from 'react'
import { ApiError, api, toApiError, unwrap } from './client'
import { dropSession, endSession, keys, queryClient, sessionEpoch } from './query'

/** The signed-in session, or null when signed out (a 401: definitive). Anything else that isn't a session
 * (network error, 5xx, 503 `auth_not_configured`) throws, and `data` stays undefined until a read succeeds.
 * The GET carries the query's abort signal, and an answer that comes after the read was cancelled or the
 * session ended (`endSession()` and login cancel it) is dropped: it must not sign anyone back in, nor clear
 * the protected queries of the session that began since. */
export const sessionQuery = queryOptions({
  queryKey: keys.session,
  queryFn: async ({ signal }) => {
    const began = sessionEpoch()
    const { data, error, response } = await api.GET('/api/v1/session', { signal })
    if (signal.aborted || began !== sessionEpoch()) throw new DOMException('The session read was superseded.', 'AbortError')
    if (response.status === 401) {
      // Ended elsewhere (expiry, key rotation, another tab): nothing protected stays cached.
      dropSession()
      return null
    }
    if (error !== undefined || !response.ok) throw toApiError(response, error)
    // Only a 401 means signed out: a success without a session body is a failed read, not a sign-out.
    if (data === undefined || data === null) throw new Error('Hestia answered the session read without a session.')
    return data
  },
  staleTime: 60_000,
  // Offline, try anyway: a paused first read would hide the retry screen behind the boot screen.
  networkMode: 'always',
})

// A sign-out still in flight. Its answer clears the cookie, so a sign-in in the same tab waits for it:
// otherwise a late DELETE would erase the cookie the new sign-in just got.
let signingOut: Promise<unknown> = Promise.resolve()

export const useSession = () => useQuery(sessionQuery)

type Session = { data: unknown; error: unknown }

/** The backend's answer when `HESTIA_API_KEY` is unset (`auth_not_configured`, 503, api/auth.py), to the very
 * first session read, else null. Other failures (a 503 from a proxy, a 500, no network) are not a setup
 * problem, and neither is a later read that fails (a blip) after an earlier one landed: the app stays up. */
export const setupError = (s: Session): ApiError | null =>
  s.data === undefined && s.error instanceof ApiError && s.error.kind === 'auth_not_configured' ? s.error : null

/** Trade the API key for the session cookie. Deliberately not a TanStack mutation: those keep their
 * variables (the key) in the mutation cache. Here the key lives only in the call, and so does the failure
 * (`onError`; the caller keeps it). Errors (`ApiError`): 401 `unauthorized` (wrong key), 429 `rate_limited`
 * (`retryAfter` seconds), 503 not configured. `onAccepted` runs once the server took the key (drop it now);
 * `onSuccess` once a fresh session read confirms the cookie works. If it doesn't (the browser refused the
 * cookie), that's an error too. */
export function useLogin() {
  const [isPending, setPending] = useState(false)
  const busy = useRef(false)
  const mutate = useCallback((key: string, opts?: { onAccepted?: () => void; onSuccess?: () => void; onError?: (e: Error) => void }) => {
    if (busy.current) return
    busy.current = true
    setPending(true)
    signingOut
      .then(() => unwrap(api.POST('/api/v1/session', { body: { key } })))
      .then(async () => {
        opts?.onAccepted?.()
        // A session read that started before the cookie was set would answer "signed out": cancel it
        // and read afresh. fetchQuery throws if the read fails, so a failure can't pass silently.
        await queryClient.cancelQueries({ queryKey: keys.session })
        const session = await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })
        if (!session) throw new Error("Hestia accepted the key, but the browser didn't keep the session cookie.")
        setPending(false)
        opts?.onSuccess?.()
      })
      .catch((e: unknown) => {
        const err = e instanceof Error ? e : new Error(String(e))
        setPending(false)
        opts?.onError?.(err)
      })
      .finally(() => (busy.current = false))
  }, [])
  return { mutate, isPending }
}

/** Sign out: the server clears the cookie, then everything protected is dropped. If the request fails
 * the session stays (the cookie would sign you straight back in): show `error` and let the user retry. */
export function useLogout() {
  return useMutation({
    mutationFn: () => {
      const done = unwrap(api.DELETE('/api/v1/session'))
      signingOut = done.catch(() => undefined)
      return done
    },
    // Only the session that asked to sign out ends: if it ended meanwhile and another began, this answer isn't its.
    onMutate: () => sessionEpoch(),
    onSuccess: (_data, _vars, began) => {
      if (began === sessionEpoch()) endSession()
    },
  })
}
