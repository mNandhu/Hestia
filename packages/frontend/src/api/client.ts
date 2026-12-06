import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Schemas = components['schemas']
export type ServiceView = Schemas['ServiceView']
export type OperationRecord = Schemas['OperationRecordView']
export type LifecycleState = Schemas['LifecycleState']

/** The management API, same origin: the session cookie rides along and the API key never lives in JS
 * (D26). Types come from `pnpm gen` (backend `openapi.json`). Mutations send JSON, which the backend's
 * origin guard requires. Prefer `unwrap(api.GET(...))` so failures arrive as `ApiError`. */
export const api = createClient<paths>({
  // Looked up per call, not once at import: a test can swap `fetch`.
  fetch: (...args) => globalThis.fetch(...args),
})

/** A non-2xx answer. `kind` is the API's error kind (`not_found`, `edit_locked`, `start_cooldown`, ...);
 * `body` keeps the rest (e.g. `errors` on `invalid_config`, `fields` on `edit_locked`). */
export class ApiError extends Error {
  readonly status: number
  readonly kind: string
  readonly body: Record<string, unknown>
  readonly retryAfter: number | null

  constructor(status: number, kind: string, message: string, body: Record<string, unknown>, retryAfter: number | null) {
    super(message)
    this.status = status
    this.kind = kind
    this.body = body
    this.retryAfter = retryAfter
  }
}

export function toApiError(response: Response, error: unknown): ApiError {
  const body = (error && typeof error === 'object' ? error : {}) as Record<string, unknown>
  const detail = body.detail
  const message = typeof detail === 'string' ? detail : Array.isArray(detail) ? 'The request was invalid.' : response.statusText || `HTTP ${response.status}`
  const kind = typeof body.kind === 'string' ? body.kind : Array.isArray(detail) ? 'validation_error' : `http_${response.status}`
  const ra = Number(response.headers.get('retry-after'))
  return new ApiError(response.status, kind, message, body, Number.isFinite(ra) && ra > 0 ? ra : null)
}

type Result<D> = { data?: D; error?: unknown; response: Response }

/** Awaits an `api.X(...)` call: its data, or throws `ApiError`. */
export async function unwrap<D>(call: Promise<Result<D>>): Promise<D> {
  const { data, error, response } = await call
  if (error !== undefined || !response.ok) throw toApiError(response, error)
  return data as D
}
