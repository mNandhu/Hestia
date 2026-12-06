import { useEffect } from 'react'
import { useServices } from '../api/liveState'
import { starRects } from '../pixel/cells'
import { groups } from '../lib/state'

/** The favicon is the star: red when something needs attention, amber while something is changing, the
 * wordmark's ink otherwise. The tab title counts issues: "(2) Hestia". */
export function useTabStatus(theme: string) {
  const services = useServices() ?? []
  const issues = services.filter(groups.issues).length
  const changing = services.some(groups.changing)
  useEffect(() => {
    document.title = (issues ? `(${issues}) ` : '') + 'Hestia'
    const cs = getComputedStyle(document.documentElement)
    const c = issues ? cs.getPropertyValue('--fail') : changing ? cs.getPropertyValue('--change') : cs.getPropertyValue('--wm-ink')
    let link = document.querySelector<HTMLLinkElement>('link[rel="icon"]')
    if (!link) {
      link = document.createElement('link')
      link.rel = 'icon'
      document.head.append(link)
    }
    link.href = 'data:image/svg+xml,' + encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 7 7" shape-rendering="crispEdges" fill="${c.trim()}">${starRects}</svg>`)
  }, [issues, changing, theme])
}
