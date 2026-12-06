// What a service has been doing: its finished starts and stops, newest first, from two sources that overlap.
// `GET .../operations` (the server's last HISTORY_MAX, refetched when the stream says one finished) and the
// stream's own copy (the snapshot's last SNAPSHOT_MAX, plus every operation finished since), so a new
// operation shows before the refetch lands. This module is the one place that merges them, decides whether
// older operations may be missing (`capped`), and turns the result into strip cells; the pages, the stream
// cache (api/live.tsx) and the hooks (api/history.ts) all go through it. Pure: no React, no clock.
import type { LifecycleState, OperationRecord } from '../api/client'
import { stripCells, type Cell } from './strip'

/** Operations the server keeps per service: `HISTORY_LIMIT` in backend `services/history.py`.
 * `GET .../operations` returns at most this many. history.test.ts compares it with the backend. */
export const HISTORY_MAX = 50

/** Operations per service in the stream's snapshot: `SNAPSHOT_OPERATIONS` in backend `api/events_stream.py`.
 * history.test.ts compares it with the backend too. */
export const SNAPSHOT_MAX = 10

export type History = {
  /** Newest first, at most HISTORY_MAX. */
  ops: OperationRecord[]
  /** Older operations may be missing: the server's ring is full, or only the snapshot's are in so far. */
  capped: boolean
  /** The full history has loaded, or failed to (`failed`). */
  loaded: boolean
  failed: boolean
}

/** Before anything has arrived. */
export const EMPTY_HISTORY: History = { ops: [], capped: false, loaded: false, failed: false }

/** Identity of an operation within a service (a record has no id): both sources serialize the same record to
 * the same `started_at`. With the service id, also a React key across services. */
export const opKey = (o: OperationRecord) => `${o.service_id}:${o.kind}:${o.started_at}`

/** Unique, newest first. Of two copies of one operation the later in `ops` wins. */
function newestFirst(ops: readonly OperationRecord[]): OperationRecord[] {
  const byKey = new Map<string, OperationRecord>()
  for (const o of ops) byKey.set(opKey(o), o)
  return [...byKey.values()].sort((a, b) => b.started_at - a.started_at)
}

/** The stream's cache for one service after `op` finished: newest *finished* first, like the server's ring
 * (which drops by completion order, not by `started_at`: a clock stepping back must not push new operations
 * out). `mergeHistory` sorts for display. A repeated delivery replaces its earlier copy. */
export const recordOperation = (list: readonly OperationRecord[] | undefined, op: OperationRecord): OperationRecord[] =>
  [op, ...(list ?? []).filter(o => opKey(o) !== opKey(op))].slice(0, HISTORY_MAX)

/** The stream's cache for one service from a snapshot's operations (the server lists them in completion
 * order, oldest first). */
export const fromSnapshot = (ops: readonly OperationRecord[]): OperationRecord[] =>
  ops.reduce<OperationRecord[]>((list, o) => recordOperation(list, o), [])

/** The full history's query state, as far as the merge cares. */
export type Full = { data: OperationRecord[] | undefined; isError: boolean }

/**
 * `full`: `GET .../operations` (`undefined`: not asked yet). `recent`: the stream's operations for the service.
 * `capped` is conservative: with no full history yet, a stream list of SNAPSHOT_MAX or more might be a
 * truncated snapshot or a short one plus what finished since, and can't be told apart.
 */
export function mergeHistory(full: Full | undefined, recent: readonly OperationRecord[] | undefined): History {
  // A full snapshot's worth of stream operations that share nothing with the REST copy may sit past a gap
  // (a reconnect that missed more than the snapshot holds), and the REST copy is then stale. Drawing both
  // would let the strip show one state across the gap, so keep only the stream's side and call it capped;
  // the refetch brings the rest back. Fewer than SNAPSHOT_MAX means the stream holds everything: no gap.
  // Only when the stream is the newer side: a stream list still from before a server restart, next to a
  // fresh REST read of the new server, is the stale one and must not hide that read.
  const rest = full?.data ?? []
  const seen = new Set(rest.map(opKey))
  const newest = (ops: readonly OperationRecord[]) => Math.max(...ops.map(o => o.started_at))
  const gap =
    (recent?.length ?? 0) >= SNAPSHOT_MAX &&
    rest.length > 0 &&
    !recent!.some(o => seen.has(opKey(o))) &&
    newest(recent!) > newest(rest)
  const all = newestFirst(gap ? recent! : [...rest, ...(recent ?? [])])
  const capped = gap || all.length > HISTORY_MAX || (full?.data ? full.data.length >= HISTORY_MAX : (recent?.length ?? 0) >= SNAPSHOT_MAX)
  const failed = !full?.data && !!full?.isError
  return { ops: all.slice(0, HISTORY_MAX), capped, loaded: !!full?.data || failed, failed }
}

/** The "last 6 hours" strip for a history. `now` and `since` are unix seconds on the server's clock; `since`
 * is when the server started, if known (an uncapped history reaches back to it). `state: null`: not managed. */
export const historyCells = (h: History, { state, now, since }: { state: LifecycleState | null; now: number; since: number | null }): Cell[] =>
  stripCells({ ops: h.ops, capped: h.capped, state, now, since })
