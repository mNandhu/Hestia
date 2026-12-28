// What the pages read of the live stream (api/live.tsx writes it): the connection, the service list, recent
// operations and the config revision, as hooks over the shared query cache, plus the clock hooks that tick
// between updates.
import { skipToken, useQuery } from '@tanstack/react-query'
import { createContext, use, useEffect, useState } from 'react'
import { own } from '../lib/state'
import type { OperationRecord, ServiceView } from './client'
import { keys } from './query'

/** A service as last received, with `at`: when it arrived (ms, `Date.now()`), so counters like `idle_s`
 * can tick between updates (see `idleNow`), and `served`: the requests in flight, or the last count
 * above zero while `serving` still holds it. */
export type LiveService = ServiceView & { at: number; served: number }
/** Recent operations per service id, newest first: the snapshot's last `SNAPSHOT_MAX`, plus every one finished
 * since (capped at `HISTORY_MAX`; both in lib/history.ts, which also keeps this list sorted and unique). Pages
 * read the merged result from `useHistory` / `useHistories` (api/history.ts), which adds the full history
 * (`GET /api/v1/services/{id}/operations` under `keys.history(id)`). Look ids up with `Object.hasOwn` (or
 * `useOperations(id)`). */
export type OperationsById = Record<string, OperationRecord[]>

/** connecting: before the first snapshot. live: streaming. reconnecting: dropped; showing the last state. */
export type Connection = 'connecting' | 'live' | 'reconnecting'

export const LiveContext = createContext<Connection>('connecting')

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

/** The config file's revision as the stream last reported it. */
export const useConfigRevision = () =>
  useQuery<string | null>({ queryKey: keys.configRevision, queryFn: skipToken }).data ?? null

/** `idle_s` advanced to `now` (ms) while nothing is in flight; the server's value otherwise. */
export const idleNow = (s: LiveService, now: number) =>
  s.in_flight > 0 ? s.idle_s : s.idle_s + Math.max(0, now - s.at) / 1000

/** How long (s) a service still shows as serving after its last request ended. A client that polls with short
 * requests would otherwise flip the page between "Serving 1" and "Idle 0s" several times a second. */
const SERVING_HOLD_S = 2

/** The requests in flight to show, steady across short gaps (`SERVING_HOLD_S`). For display only: actions
 * and their dialogs go by `in_flight`. */
export const serving = (s: LiveService, now: number) =>
  s.in_flight || (s.state === 'ready' && idleNow(s, now) < SERVING_HOLD_S ? s.served : 0)

/** A view as received at `at` (ms), following `prev`, the last one of the same service. */
export const received = (v: ServiceView, at: number, prev?: LiveService): LiveService =>
  ({ ...v, at, served: v.in_flight || (prev ? serving(prev, at) : 0) })

/** `Date.now()`, re-rendering every `ms`. For countdowns and "x ago". */
export function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}
