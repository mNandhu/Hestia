// The live stream (D23): `GET /api/v1/events`. Every connect starts with a full snapshot, then deltas; a
// reconnect re-snapshots. This is the only writer of the `services`, `operations` and `config-revision`
// queries: pages read them through the hooks below and never fetch the service list themselves.
import { skipToken, useQuery, type Query } from '@tanstack/react-query'
import { createContext, use, useEffect, useState, type ReactNode } from 'react'
import { forgetState, resetStates, trackStates } from '../lib/changes'
import { fromSnapshot, recordOperation } from '../lib/history'
import { own } from '../lib/state'
import { useToast } from '../ui/toast'
import type { OperationRecord, Schemas, ServiceView } from './client'
import { keys, queryClient } from './query'

/** A service as last received, with `at`: when it arrived (ms, `Date.now()`), so counters like `idle_s`
 * can tick between updates (see `idleNow`). */
export type LiveService = ServiceView & { at: number }
/** Recent operations per service id, newest first: the snapshot's last `SNAPSHOT_MAX`, plus every one finished
 * since (capped at `HISTORY_MAX`; both in lib/history.ts, which also keeps this list sorted and unique). Pages
 * read the merged result from `useHistory` / `useHistories` (api/history.ts), which adds the full history
 * (`GET /api/v1/services/{id}/operations` under `keys.history(id)`). Look ids up with `Object.hasOwn` (or
 * `useOperations(id)`). */
export type OperationsById = Record<string, OperationRecord[]>

/** connecting: before the first snapshot. live: streaming. reconnecting: dropped; showing the last state. */
export type Connection = 'connecting' | 'live' | 'reconnecting'

const LiveContext = createContext<Connection>('connecting')

/** Forget full histories (`keys.history(id)`), in-flight reads included. */
function dropHistories(which: (q: Query) => boolean) {
  const filters = { queryKey: keys.historyAll, predicate: which }
  void queryClient.cancelQueries(filters)
  queryClient.removeQueries(filters)
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const [conn, setConn] = useState<Connection>('connecting')
  const toast = useToast()

  useEffect(() => {
    let es: EventSource | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let delay = 1000
    let dropped = false
    let everLive = false
    const data = <T,>(e: Event) => JSON.parse((e as MessageEvent<string>).data) as T
    const setServices = (f: (list: LiveService[]) => LiveService[]) =>
      queryClient.setQueryData<LiveService[]>(keys.services, old => f(old ?? []))

    const down = () => {
      dropped = true
      setConn(everLive ? 'reconnecting' : 'connecting')
    }
    const open = () => {
      es?.close()
      es = new EventSource('/api/v1/events')
      es.addEventListener('snapshot', e => {
        const s = data<Schemas['SnapshotEvent']>(e), at = Date.now()
        trackStates(s.services, at, true)
        // Histories of services gone while we were away: the id may come back as a different service.
        const ids = new Set(s.services.map(v => v.id))
        dropHistories(q => !ids.has(String(q.queryKey[1])))
        queryClient.setQueryData<LiveService[]>(keys.services, s.services.map(v => ({ ...v, at })))
        // The snapshot lists each service's operations oldest first; the cache keeps newest first.
        queryClient.setQueryData<OperationsById>(keys.operations, byId(Object.entries(s.operations).map(([id, ops]) => [id, fromSnapshot(ops)])))
        queryClient.setQueryData(keys.configRevision, s.config_revision)
        if (dropped && everLive) {
          void queryClient.invalidateQueries({ queryKey: keys.config })
          void queryClient.invalidateQueries({ queryKey: keys.metrics })
          void queryClient.invalidateQueries({ queryKey: keys.historyAll }) // missed while we were away
          toast('Reconnected. State refreshed.')
        }
        dropped = false
        everLive = true
        delay = 1000
        setConn('live')
      })
      es.addEventListener('service.updated', e => {
        const v = { ...data<Schemas['ServiceUpdatedEvent']>(e).service, at: Date.now() }
        trackStates([v], v.at, false)
        setServices(list => (list.some(x => x.id === v.id) ? list.map(x => (x.id === v.id ? v : x)) : [...list, v]))
      })
      es.addEventListener('service.removed', e => {
        const id = data<Schemas['ServiceRemovedEvent']>(e).service_id
        forgetState(id)
        dropHistories(q => q.queryKey[1] === id)
        setServices(list => list.filter(x => x.id !== id))
        // The backend forgets a removed service's history; so do we (an id may be added again).
        queryClient.setQueryData<OperationsById>(keys.operations, old => byId(Object.entries(old ?? {}).filter(([k]) => k !== id)))
      })
      es.addEventListener('operation.finished', e => {
        const op = data<Schemas['OperationFinishedEvent']>(e).operation
        queryClient.setQueryData<OperationsById>(keys.operations, old =>
          byId([...Object.entries(old ?? {}).filter(([k]) => k !== op.service_id), [op.service_id, recordOperation(own(old, op.service_id), op)]]),
        )
        void queryClient.invalidateQueries({ queryKey: keys.history(op.service_id) })
        void queryClient.invalidateQueries({ queryKey: keys.metrics })
      })
      es.addEventListener('config.changed', e => {
        const c = data<Schemas['ConfigChangedEvent']>(e).change
        queryClient.setQueryData(keys.configRevision, c.revision_after)
        void queryClient.invalidateQueries({ queryKey: keys.config })
      })
      // The server cut us off (we fell behind): reconnect for a fresh snapshot.
      es.addEventListener('reset', () => {
        down()
        open()
      })
      es.onerror = () => {
        down()
        // CONNECTING: the browser retries by itself. CLOSED: an HTTP error (e.g. 401 after the session
        // ended); re-check the session (the auth gate takes over if it's gone) and retry with backoff.
        if (es?.readyState === EventSource.CLOSED) {
          void queryClient.invalidateQueries({ queryKey: keys.session })
          clearTimeout(timer)
          timer = setTimeout(open, delay)
          delay = Math.min(delay * 2, 15_000)
        }
      }
    }
    open()
    return () => {
      clearTimeout(timer)
      es?.close()
      resetStates()
    }
  }, [toast])

  // Stale view: colours fade and a light dither covers the page until the stream is back.
  useEffect(() => {
    document.body.classList.toggle('stale', conn === 'reconnecting')
    return () => document.body.classList.remove('stale')
  }, [conn])

  return <LiveContext value={conn}>{children}</LiveContext>
}

/** The stream's state. Disable actions unless it's `live`. */
export const useConnection = () => use(LiveContext)

/** Every service, in registry order. `undefined` until the first snapshot. */
export const useServices = () => useQuery<LiveService[]>({ queryKey: keys.services, queryFn: skipToken }).data

/** One service: `undefined` before the first snapshot, `null` when there's no service with that id. Only
 * re-renders when that service changes. */
export const useService = (id: string) =>
  useQuery<LiveService[], Error, LiveService | null>({
    queryKey: keys.services,
    queryFn: skipToken,
    select: list => list.find(s => s.id === id) ?? null,
  }).data

/** Recent operations for one service (newest first), or all of them by id. */
export function useOperations(): OperationsById | undefined
export function useOperations(id: string): OperationRecord[] | undefined
export function useOperations(id?: string) {
  const all = useQuery<OperationsById>({ queryKey: keys.operations, queryFn: skipToken }).data
  return id === undefined ? all : own(all, id)
}

// Service ids are user data: `own` (never the prototype's `constructor`, ...) reads them.
const byId = (entries: [string, OperationRecord[]][]): OperationsById => Object.fromEntries(entries)

/** The config file's revision as the stream last reported it. */
export const useConfigRevision = () =>
  useQuery<string | null>({ queryKey: keys.configRevision, queryFn: skipToken }).data ?? null

/** `idle_s` advanced to `now` (ms) while nothing is in flight; the server's value otherwise. */
export const idleNow = (s: LiveService, now: number) =>
  s.in_flight > 0 ? s.idle_s : s.idle_s + Math.max(0, now - s.at) / 1000

/** `Date.now()`, re-rendering every `ms`. For countdowns and "x ago". */
export function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}
