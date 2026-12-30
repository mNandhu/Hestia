import { queryOptions, useQuery } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from './client'
import { keys } from './query'

/** `GET /api/v1/config`: the services as written in hestia.yml, `revision` (send it as `If-Match` on
 * writes), `edit_level` and each field's `tiers`. The live stream invalidates it on `config.changed`. */
export type ConfigSnapshot = Schemas['ConfigView'] & { raw: string }

export function configSnapshot(raw: string): ConfigSnapshot {
  return { ...JSON.parse(raw) as Schemas['ConfigView'], raw }
}

export const configQuery = queryOptions({
  queryKey: keys.config,
  queryFn: async () => configSnapshot(await unwrap(api.GET('/api/v1/config', { parseAs: 'text' }))),
})
export const useConfig = () => useQuery(configQuery)

/** `GET .../health`: one probe of a service's health path (or a TCP connect). Only ever run on demand
 * (`refetch`), never retried, and gone once nothing shows it: a result is a moment's answer. The GET carries the
 * query's abort signal, so leaving the page cancels a slow probe (a fetching query isn't collected, and
 * reopening the page would otherwise inherit it). `networkMode: 'always'`: offline, the click fails at once
 * instead of being queued to run on reconnect while the button looks idle. */
export const healthQuery = (id: string) =>
  queryOptions({
    queryKey: keys.health(id),
    queryFn: ({ signal }) => unwrap(api.GET('/api/v1/services/{service_id}/health', { params: { path: { service_id: id } }, signal })),
    enabled: false,
    retry: false,
    gcTime: 0,
    networkMode: 'always',
  })

/** How long after one read of an open log the next one starts. */
export const LOGS_REFRESH_S = 5

/** `GET .../logs`: runs the service's `logs` command. Dropped as soon as nothing shows it. */
export const logsQuery = (id: string) =>
  queryOptions({
    queryKey: keys.logs(id),
    queryFn: ({ signal }) => unwrap(api.GET('/api/v1/services/{service_id}/logs', { params: { path: { service_id: id } }, signal })),
    retry: false,
    gcTime: 0,
  })

/** `GET .../options`: runs the service's `choose` command (D43). Only when asked: once per opened panel. */
export const optionsQuery = (id: string) =>
  queryOptions({
    queryKey: keys.options(id),
    queryFn: ({ signal }) => unwrap(api.GET('/api/v1/services/{service_id}/options', { params: { path: { service_id: id } }, signal })),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  })

/** What the `choose` command printed when it failed the start at `failedAt`. Doesn't run it. */
export const lastOptionsQuery = (id: string, failedAt: number) =>
  queryOptions({
    queryKey: keys.lastOptions(id, failedAt),
    queryFn: ({ signal }) => unwrap(api.GET('/api/v1/services/{service_id}/options', { params: { path: { service_id: id }, query: { run: false } }, signal })),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  })

/** `GET /api/v1/metrics`: uptime and per-service counters (requests, wakes, stops). */
export const metricsQuery = queryOptions({
  queryKey: keys.metrics,
  queryFn: () => unwrap(api.GET('/api/v1/metrics')),
  refetchInterval: 30_000,
})
export const useMetrics = () => useQuery(metricsQuery)
