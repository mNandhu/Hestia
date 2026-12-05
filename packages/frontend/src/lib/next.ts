/** Where to go after signing in: `next` only if it parses to this origin and a dashboard page
 * (Services, Activity, Config), else /services. Guards against open redirects (`//host`, `/\host`,
 * encoded slashes) and against landing back on /login. */
export function safeNext(next: string | null): string {
  if (!next) return '/services'
  try {
    const u = new URL(next, location.origin)
    if (u.origin !== location.origin || !/^\/(services|activity|config)(\/|$)/.test(u.pathname)) return '/services'
    return u.pathname + u.search + u.hash
  } catch {
    return '/services'
  }
}
