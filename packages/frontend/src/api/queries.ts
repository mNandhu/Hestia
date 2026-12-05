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

/** `GET /api/v1/metrics`: uptime and per-service counters (requests, wakes, stops). */
export const metricsQuery = queryOptions({
  queryKey: keys.metrics,
  queryFn: () => unwrap(api.GET('/api/v1/metrics')),
  refetchInterval: 30_000,
})
export const useMetrics = () => useQuery(metricsQuery)
