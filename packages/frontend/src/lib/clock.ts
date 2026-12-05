// The server's clock, as seen from the browser. Start and stop times come from the server (unix seconds); the
// strip and "4m ago" compare them with now, so a browser clock that's off would shift or hide them. Every API
// response carries a `Date` header (1 s resolution): the offset follows it when it's off by more than that.
let offset = 0
let known = false

/** Called for every API response (api/query.ts). */
export function sampleServerDate(header: string | null) {
  const server = header ? Date.parse(header) : NaN
  if (!Number.isFinite(server)) return
  const next = server + 500 - Date.now() // the header truncates to the second: take the middle
  if (!known || Math.abs(next - offset) > 1500) offset = next
  known = true
}

/** A browser time (ms, `Date.now()` / `useNow`) on the server's clock. */
export const serverTime = (now: number) => now + offset
