import { MutationCache, QueryCache, QueryClient } from '@tanstack/react-query'
import { ApiError, api } from './client'
import { sampleServerDate } from '../lib/clock'

/** Query keys. The live stream (live.tsx) owns `services`, `operations` and `config-revision`;
 * nothing else writes them. */
export const keys = {
  session: ['session'] as const,
  services: ['services'] as const,
  operations: ['operations'] as const,
  /** A service's full operation history (`GET .../operations`, oldest first, up to 50); the stream
   * invalidates it when an operation finishes and on reconnect. */
  history: (id: string) => ['history', id] as const,
  historyAll: ['history'] as const,
  configRevision: ['config-revision'] as const,
  config: ['config'] as const,
  metrics: ['metrics'] as const,
}

/** The session is gone (signed out, expired, key rotated): drop every protected query and stop
 * in-flight reads, then mark the session signed out so the auth gate sends the user to /login. */
export function endSession() {
  void queryClient.cancelQueries({ predicate: q => q.queryKey[0] !== keys.session[0] })
  queryClient.removeQueries({ predicate: q => q.queryKey[0] !== keys.session[0] })
  queryClient.setQueryData(keys.session, null)
}

const unauthorized = (e: unknown) => {
  if (e instanceof ApiError && e.status === 401) endSession()
}

export const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: unauthorized }),
  mutationCache: new MutationCache({ onError: unauthorized }),
  defaultOptions: {
    queries: {
      retry: (n, e) => !(e instanceof ApiError && e.status < 500) && n < 2,
      refetchOnWindowFocus: false,
    },
  },
})

// The stream's data must outlive any page that reads it: no garbage collection while signed in
// (endSession clears it).
for (const k of [keys.services, keys.operations, keys.configRevision]) queryClient.setQueryDefaults(k, { gcTime: Infinity })

// A 401 anywhere but the session endpoint means the session ended.
api.use({
  onResponse({ request, response }) {
    sampleServerDate(response.headers.get('date'))
    if (response.status === 401 && new URL(request.url).pathname !== '/api/v1/session') endSession()
  },
})
