// A service's start/stop history for the strips and event lists: `GET .../operations` (the server's last
// 50, which the stream invalidates as operations finish) merged with what the stream has brought since, so
// a new operation shows before the refetch lands. Newest first.
import { queryOptions, useQueries } from '@tanstack/react-query'
import { useMemo } from 'react'
import { api, unwrap, type OperationRecord } from './client'
import { HISTORY_MAX, useOperations } from './live'
import { keys } from './query'
import { own } from '../lib/state'

/** The stream snapshot carries this many per service (the server keeps `HISTORY_MAX`). */
const SNAPSHOT_MAX = 10

export const historyQuery = (id: string) =>
  queryOptions({
    queryKey: keys.history(id),
    queryFn: () => unwrap(api.GET('/api/v1/services/{service_id}/operations', { params: { path: { service_id: id } } })),
  })

export type History = {
  /** Newest first, at most HISTORY_MAX. */
  ops: OperationRecord[]
  /** Older operations may be missing (the server dropped them, or only the snapshot's are in yet). */
  capped: boolean
  /** The full history has loaded, or failed to (`failed`). */
  loaded: boolean
  failed: boolean
}

const opKey = (o: OperationRecord) => `${o.kind}:${o.started_at}`

type Full = { data: OperationRecord[] | undefined; isError: boolean }

export function mergeHistory(full: Full | undefined, recent: OperationRecord[] | undefined): History {
  const byKey = new Map<string, OperationRecord>()
  for (const o of [...(full?.data ?? []), ...(recent ?? [])]) byKey.set(opKey(o), o)
  const all = [...byKey.values()].sort((a, b) => b.started_at - a.started_at)
  const ops = all.slice(0, HISTORY_MAX)
  const capped = all.length > HISTORY_MAX || (full?.data ? full.data.length >= HISTORY_MAX : (recent?.length ?? 0) >= SNAPSHOT_MAX)
  const failed = !full?.data && !!full?.isError
  return { ops, capped, loaded: !!full?.data || failed, failed }
}

// Only what mergeHistory reads, so the merged histories (and everything drawn from them) stay the same objects
// until a history or the stream's operations actually change.
const pick = (rs: { data?: OperationRecord[]; isError: boolean }[]): Full[] => rs.map(r => ({ data: r.data, isError: r.isError }))

/** Histories for several services, by id. */
export function useHistories(ids: readonly string[]): Record<string, History> {
  const recent = useOperations()
  const full = useQueries({ queries: ids.map(historyQuery), combine: pick })
  const key = ids.join('\n')
  return useMemo(
    () => Object.fromEntries(key.split('\n').filter(Boolean).map((id, i) => [id, mergeHistory(full[i], own(recent, id))])),
    [key, full, recent],
  )
}

export const useHistory = (id: string): History => own(useHistories([id]), id) ?? mergeHistory(undefined, undefined)
