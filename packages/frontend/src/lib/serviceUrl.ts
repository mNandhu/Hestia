/** The address to share for a service, or null while the gateway's own port isn't known. */
export function serviceUrl(id: string, host: string, { port, ownPort, domain }: { port?: number; ownPort?: number | null; domain?: string | null }): string | null {
  if (domain && port != null) return `http://${id}.${domain}:${port}/`
  if (ownPort != null) return `http://${host}:${ownPort}/`
  return port != null ? `http://${host}:${port}/services/${encodeURIComponent(id)}` : null
}
