import { QueryClient } from '@tanstack/react-query'
import type { Middleware } from 'openapi-fetch'
import { ApiError, api } from './client'
import { sampleServerDate } from '../lib/clock'

/** Query keys. The live stream (live.tsx) owns `services`, `operations` and `config-revision`;
 * nothing else writes them. */
export const keys = {
  session: ['session'] as const,
  services: ['services'] as const,
  operations: ['operations'] as const,
  /** A service's full operation history (`GET .../operations`, oldest first, up to `HISTORY_MAX`); the stream
   * invalidates it when an operation finishes and on reconnect. */
  history: (id: string) => ['history', id] as const,
  historyAll: ['history'] as const,
  configRevision: ['config-revision'] as const,
  config: ['config'] as const,
  metrics: ['metrics'] as const,
  /** One on-demand health probe; never kept once nothing shows it. */
  /** Start, stop and restart runs (mutations, not queries). */
  control: ['control'] as const,
  health: (id: string) => ['health', id] as const,
  /** A service's own log, while its panel is open. */
  logs: (id: string) => ['logs', id] as const,
  /** What its `choose` command offers, while its panel is open; or that command's last answer. */
  options: (id: string) => ['options', id] as const,
  lastOptions: (id: string, failedAt: number) => ['options', id, failedAt] as const,
}

/** Which session this is: bumped whenever one ends. An action that outlives a session (a confirm dialog
 * left open, a start still running) compares it with the epoch it began in, so the next session never
 * inherits its toast, its busy state or its lock. */
let epoch = 0
export const sessionEpoch = () => epoch

/** Forget everything the ended session owned: protected queries (in-flight reads included) and the start/stop
 * runs shown as busy. The epoch moves on, so what is still running can't report into the next session. */
export function dropSession() {
  epoch++
  void queryClient.cancelQueries({ predicate: q => q.queryKey[0] !== keys.session[0] })
  queryClient.removeQueries({ predicate: q => q.queryKey[0] !== keys.session[0] })
  const runs = queryClient.getMutationCache()
  for (const m of runs.findAll({ mutationKey: keys.control })) runs.remove(m)
}

/** The session is gone (signed out, expired, key rotated): drop everything protected, then mark the session
 * signed out so the auth gate sends the user to /login. A session read still in flight is cancelled *first*
 * (its answer belongs to the session that ended and must not land over the "signed out"); the cancel is
 * synchronous, so the write below can't be reverted or overwritten by it. */
export function endSession() {
  void queryClient.cancelQueries({ queryKey: keys.session })
  dropSession()
  queryClient.setQueryData(keys.session, null)
}

export const queryClient = new QueryClient({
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

/** The epoch each request began in. */
const began = new WeakMap<Request, number>()

/** Whether a 401 to this request means the current session ended: it is not the session endpoint's own
 * answer (a wrong key, or the session read, which handles its 401 itself) and it was asked in the current
 * epoch, still wanted. An answer to a request from a session that has since ended says nothing about the
 * one signed in now. */
export function endsSession(request: Request, response: Response): boolean {
  return (
    response.status === 401 &&
    new URL(request.url).pathname !== '/api/v1/session' &&
    !request.signal.aborted &&
    began.get(request) === epoch
  )
}

/** The only place a 401 from the API ends the session: every call goes through `api`, so the query and
 * mutation caches have no handler of their own (they'd answer without knowing which session asked). */
export const sessionGuard: Middleware = {
  onRequest({ request }) {
    began.set(request, epoch)
  },
  onResponse({ request, response }) {
    sampleServerDate(response.headers.get('date'))
    if (endsSession(request, response)) endSession()
  },
}
api.use(sessionGuard)
