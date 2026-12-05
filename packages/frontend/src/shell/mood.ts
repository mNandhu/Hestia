// Hestia's mood in the status line follows the fleet, and what she says when hovered gathers the facts
// behind it (all of them are on the page anyway). Spec: docs/design/README.md, "Hestia".
import { idleNow, type Connection, type LiveService } from '../api/live'
import type { Mood } from '../pixel/hestia'
import { dur, groups, managed, plural } from '../lib/state'

export function moodOf(services: LiveService[], conn: Connection): Mood {
  if (conn === 'reconnecting') return 'curious' // looking around for the connection
  if (services.some(groups.issues)) return 'alarmed' // failed or unknown
  if (services.some(s => groups.changing(s) || s.waiting > 0)) return 'busy' // waking or stopping something, requests queued
  const m = services.filter(managed)
  if (m.length && m.every(s => s.state === 'cold')) return 'dozing' // everything she manages is asleep
  return 'quiet' // awake services just serving: nothing for her to do
}

/** A line of text with service ids in bold: `[text, id, text, id, ...]` (odd entries are ids). */
export type Said = string[]

export function herSays(services: LiveService[], conn: Connection, now: number): Said {
  const few = (list: LiveService[], f: (s: LiveService) => Said): Said => {
    const out = list.slice(0, 2).flatMap((s, i) => (i ? [' ', ...f(s)] : f(s)))
    return list.length > 2 ? join(out, ` And ${list.length - 2} more.`) : out
  }
  switch (moodOf(services, conn)) {
    case 'curious':
      return ["I've lost the connection. You're seeing what I last saw while I reconnect."]
    case 'alarmed':
      return few(services.filter(groups.issues), s =>
        s.state === 'failed'
          ? ['', s.id, ` won't start${s.last_error ? `: ${s.last_error.kind}${s.last_error.exit_code != null ? `, exit ${s.last_error.exit_code}` : ''}` : ''}.`]
          : ["I can't tell if ", s.id, ` is up${s.problems[0] ? `: ${s.problems[0].message.replace(/^The /, 'its ').replace(/\.$/, '')}` : ''}.`],
      )
    case 'busy':
      return few(services.filter(s => groups.changing(s) || s.waiting > 0), s =>
        s.state === 'starting'
          ? ['Waking ', s.id, `${s.waiting ? `, ${plural(s.waiting, 'request')} waiting` : ''}.`]
          : s.state === 'stopping'
            ? ['Putting ', s.id, ' to sleep.']
            : ['', s.id, ` has ${plural(s.waiting, 'request')} queued.`],
      )
    case 'dozing':
      return ["Everything's asleep. I'll wake a service when a request comes in."]
    default: {
      if (!services.length) return ['No services yet.']
      const left = (s: LiveService) => (s.idle_timeout_s ?? 0) - idleNow(s, now)
      const next = services
        .filter(s => s.state === 'ready' && s.idle_timeout_s && !s.in_flight)
        .sort((a, b) => left(a) - left(b))[0]
      const serving = services.reduce((n, s) => n + s.in_flight, 0)
      const head = `All quiet: ${services.filter(groups.awake).length} awake, ${services.filter(groups.asleep).length} asleep${serving ? `, ${plural(serving, 'request')} in flight` : ''}.`
      return next ? [`${head} `, next.id, ` goes to sleep in ${dur(left(next))}.`] : [head]
    }
  }
}

// Append text to a Said, keeping ids on odd indexes.
const join = (s: Said, text: string): Said => (s.length % 2 ? [...s.slice(0, -1), s[s.length - 1] + text] : [...s, text])
