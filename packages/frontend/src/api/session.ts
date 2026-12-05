import { queryOptions, useMutation, useQuery } from '@tanstack/react-query'
import { useCallback, useRef, useState } from 'react'
import { ApiError, api, toApiError, unwrap } from './client'
import { endSession, keys, queryClient } from './query'

/** The signed-in session, or null when signed out. 503 `auth_not_configured` throws (no API key set). */
export const sessionQuery = queryOptions({
  queryKey: keys.session,
  queryFn: async () => {
    const { data, error, response } = await api.GET('/api/v1/session')
    if (response.status === 401) {
      // Ended elsewhere (expiry, key rotation, another tab): nothing protected stays cached.
      queryClient.removeQueries({ predicate: q => q.queryKey[0] !== keys.session[0] })
      return null
    }
    if (error !== undefined || !response.ok) throw toApiError(response, error)
    return data ?? null
  },
  staleTime: 60_000,
})

export const useSession = () => useQuery(sessionQuery)

/** Trade the API key for the session cookie. Deliberately not a TanStack mutation: those keep their
 * variables (the key) in the mutation cache. Here the key lives only in the call. Errors (`ApiError`):
 * 401 `unauthorized` (wrong key), 429 `rate_limited` (`retryAfter` seconds), 503 not configured.
 * `onAccepted` runs once the server took the key (drop it now); `onSuccess` once a fresh session read
 * confirms the cookie works. If it doesn't (the browser refused the cookie), that's an error too. */
export function useLogin() {
  const [state, setState] = useState<{ isPending: boolean; error: ApiError | Error | null }>({ isPending: false, error: null })
  const busy = useRef(false)
  const mutate = useCallback((key: string, opts?: { onAccepted?: () => void; onSuccess?: () => void; onError?: (e: Error) => void }) => {
    if (busy.current) return
    busy.current = true
    setState({ isPending: true, error: null })
    unwrap(api.POST('/api/v1/session', { body: { key } }))
      .then(async () => {
        opts?.onAccepted?.()
        // A session read that started before the cookie was set would answer "signed out": cancel it
        // and read afresh. fetchQuery throws if the read fails, so a failure can't pass silently.
        await queryClient.cancelQueries({ queryKey: keys.session })
        const session = await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })
        if (!session) throw new Error("Hestia accepted the key, but the browser didn't keep the session cookie.")
        setState({ isPending: false, error: null })
        opts?.onSuccess?.()
      })
      .catch((e: unknown) => {
        const err = e instanceof Error ? e : new Error(String(e))
        setState({ isPending: false, error: err })
        opts?.onError?.(err)
      })
      .finally(() => (busy.current = false))
  }, [])
  const reset = useCallback(() => setState({ isPending: false, error: null }), [])
  return { mutate, reset, ...state }
}

/** Sign out: the server clears the cookie, then everything protected is dropped. If the request fails
 * the session stays (the cookie would sign you straight back in): show `error` and let the user retry. */
export function useLogout() {
  return useMutation({
    mutationFn: () => unwrap(api.DELETE('/api/v1/session')),
    onSuccess: endSession,
  })
}
