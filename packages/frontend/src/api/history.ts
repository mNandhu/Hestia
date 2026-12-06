// The hooks over lib/history.ts: a service's full history (`GET .../operations`) read next to the stream's
// operations, merged by `mergeHistory` so every page gets the same answer.
import { queryOptions, useQueries } from '@tanstack/react-query'
import { useMemo } from 'react'
import { EMPTY_HISTORY, mergeHistory, type Full, type History } from '../lib/history'
import { serverTime } from '../lib/clock'
import { own } from '../lib/state'
import { api, unwrap, type OperationRecord } from './client'
import { useOperations } from './liveState'
import { keys } from './query'
import { useMetrics } from './queries'

export const historyQuery = (id: string) =>
  queryOptions({
    queryKey: keys.history(id),
    queryFn: () => unwrap(api.GET('/api/v1/services/{service_id}/operations', { params: { path: { service_id: id } } })),
  })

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

export const useHistory = (id: string): History => own(useHistories([id]), id) ?? EMPTY_HISTORY

/** When the server started (unix s), from the metrics' uptime: an uncapped history reaches back to it. */
export function useServerStart(): number | null {
  const m = useMetrics()
  return m.data ? serverTime(m.dataUpdatedAt) / 1000 - m.data.uptime_s : null
}
