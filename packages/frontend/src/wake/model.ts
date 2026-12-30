// The "starting up" page (P5.5): what to show for one look at `/_hestia/status/<id>`. Pure, so it's tested
// without a browser (model.test.ts).
import { own } from '../lib/state'
import type { Look } from './scene'

/** `GET /_hestia/status/<id>` on the proxy listener. */
export type WakeStatus = {
  id: string
  state: 'cold' | 'starting' | 'ready' | 'stopping' | 'failed' | 'unknown' | null
  /** Kept off: requests don't start it (D34). */
  held: boolean
  /** Seconds in this state. */
  for_s: number
  /** How long a good start usually takes (median of the recent ones), if any. */
  expected_s: number | null
  /** Why the last start failed: kind and exit code only (never command output). */
  error: { kind: string; exit_code: number | null } | null
  /** A failed start backs off: seconds until a request may wake it again. */
  retry_in_s: number
  /** Something is under way (a wake, a start, a stop, a look). */
  waking: boolean
  /** The node in use, if this page asks for one (D40). */
  node: string | null
  /** The nodes to choose from: set while the page is to ask, null otherwise. */
  nodes: string[] | null
  /** The arguments to choose (D41), likewise. */
  arguments: { name: string; label: string; value: string; choices: string[] }[] | null
  /** What the service's `choose` command offers (D43), best first: set while the page is to ask, if it has one.
   * `same`: what it last started with. */
  options: { checking: boolean; failed: boolean; note: string | null; list: WakeOption[] } | null
  /** What that command, or this page, decided for the start in progress: "compute3, GPU 1". */
  chosen: string | null
  /** A stop ended the last start (D42). */
  cancelled: boolean
}

export type WakeOption = { label: string; node: string | null; arguments: Record<string, string>; reason: string | null; same: boolean }

/** What was selected on this page, by argument name. */
export type Picks = Record<string, string>

export type WakeView = Look & {
  /** The heading for screen readers and the tab; on screen the picture and the big name say it. */
  title: string
  line: string
  /** A second, quieter line. */
  note: string | null
  /** Reload the page after this long: into the app once it's ready, or to wake it again when nothing is
   * waking it (it was stopped meanwhile, or the wake was refused). */
  reloadAfterMs: number | null
  /** Offer "Try again". */
  retry: boolean
  /** Offer these nodes; picking one starts the service there. */
  nodes: { name: string; last: boolean; disabled: boolean }[] | null
  /** Offer these arguments, with what is selected. */
  arguments: { name: string; label: string; value: string; choices: string[] }[] | null
  /** Offer these combinations; picking one starts the service with it. */
  options: (WakeOption & { best: boolean; disabled: boolean })[] | null
  /** Fold the nodes and arguments away: they are for what the options leave out. */
  folded: boolean
  /** Offer "Start": there are arguments to select but no node to pick. */
  start: { disabled: boolean } | null
  /** Offer "Cancel start": it is starting. */
  cancel: boolean
}

const two = (n: number) => String(n).padStart(2, '0')

/** 45s, 1m 05s, 12m, 1h 05m: from ten minutes up, seconds are noise. */
export function span(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 10) return s % 60 ? `${m}m ${two(s % 60)}s` : `${m}m`
  if (m < 60) return `${m}m`
  return m % 60 ? `${Math.floor(m / 60)}h ${two(m % 60)}m` : `${Math.floor(m / 60)}h`
}

/** Long enough to see it wake. */
export const READY_MS = 700
/** Nothing is waking it: load the page again (which wakes it), at most this often. */
export const STALLED_MS = 4000

/** `tookS`: how long the start took, if this page saw it through. */
export function view(s: WakeStatus, tookS: number | null = null, picks: Picks = {}): WakeView {
  const v = viewFor(s, tookS)
  if (s.nodes || s.arguments || s.options) return choice(s, v, picks)
  // One that was stopped on purpose stays down until someone asks.
  const stalled = !s.waking && !s.held && !s.cancelled && (s.state === 'cold' || s.state === 'unknown')
  return stalled ? { ...v, reloadAfterMs: STALLED_MS } : v
}

/** What the status will say once the pick is taken. */
export const pickedStatus = (s: WakeStatus, node: string | null, chosen: string | null = null): WakeStatus => ({ ...s, chosen, options: null, state: 'starting', for_s: 0, error: null, retry_in_s: 0, waking: true, node, nodes: null, arguments: null })

/** Waiting for a choice. A failed start is still explained; the same choice has to sit out the backoff. */
function choice(s: WakeStatus, v: WakeView, picks: Picks): WakeView {
  const failed = s.state === 'failed'
  const args = s.arguments?.map(a => ({ ...a, value: own(picks, a.name) ?? a.value })) ?? null
  const same = !s.arguments?.some((a, i) => args![i].value !== a.value)
  // When only the choosing failed, no choice was tried yet: none has to wait.
  const waits = failed && s.retry_in_s > 0 && s.error?.kind !== 'choose_failed'
  const backingOff = same && waits
  const again = waits ? `available again in ${span(Math.ceil(s.retry_in_s))}` : ''
  const note = s.nodes
    ? `Last attempt on ${s.node}${again && `, ${again}`}. Select a node to try again.`
    : `The same options are ${again}.`
  const offer = s.options
  if (offer) {
    const line = offer.checking ? 'Checking the available options'
      : offer.failed ? (offer.note ?? 'The available options could not be determined')
        : offer.list.length ? 'Select an option to start the service' : (offer.note ?? 'No options were suggested')
    return {
      ...v,
      phase: failed ? 'fail' : 'wait',
      title: `Select an option for ${s.id}`,
      line: failed ? v.line : line,
      note: failed ? (again ? `The same option is ${again}.` : offer.checking || !offer.list.length ? line : null) : offer.list.length ? offer.note : null,
      progress: null,
      reloadAfterMs: null,
      retry: false,
      options: offer.list.map((o, i) => ({ ...o, best: i === 0, disabled: o.same && waits })),
      folded: offer.checking || offer.list.length > 0,
      nodes: s.nodes?.map(name => ({ name, last: name === s.node, disabled: backingOff && name === s.node })) ?? null,
      arguments: args,
      start: s.nodes ? null : { disabled: backingOff },
    }
  }
  return {
    ...v,
    phase: failed ? 'fail' : 'wait',
    title: s.nodes ? `Select a node for ${s.id}` : `Select options for ${s.id}`,
    line: failed ? v.line : s.nodes ? 'Select a node to start the service' : 'Select options and start the service',
    note: failed && (s.nodes || again) ? note : null,
    progress: null,
    reloadAfterMs: null,
    retry: false,
    nodes: s.nodes?.map(name => ({ name, last: name === s.node, disabled: backingOff && name === s.node })) ?? null,
    arguments: args,
    start: s.nodes ? null : { disabled: backingOff },
  }
}

function viewFor(s: WakeStatus, tookS: number | null): WakeView {
  const base = { progress: null, note: null, reloadAfterMs: null, retry: false, nodes: null, arguments: null, options: null, folded: false, start: null, cancel: false }
  if (s.held && (s.state === 'cold' || s.state === 'failed' || s.state === 'stopping'))
    return { ...base, phase: 'wait', title: `${s.id} is kept off`, line: 'This service is kept off', note: 'It can be started or resumed from the dashboard.' }
  if (s.cancelled && !s.waking && s.state === 'cold')
    return { ...base, phase: 'wait', title: `${s.id} was stopped`, line: 'The service was stopped while it was starting', retry: true }
  if (s.cancelled && s.state === 'stopping')
    return { ...base, phase: 'wait', title: `${s.id} is being stopped`, line: 'The start was cancelled' }
  switch (s.state) {
    case 'ready':
    case null: // not managed: nothing to wait for
      return { ...base, phase: 'ready', title: `${s.id} is awake`, line: tookS != null && tookS >= 1 ? `Took ${span(tookS)}. Opening it now.` : 'Opening it now.', reloadAfterMs: READY_MS }
    case 'failed':
      return {
        ...base,
        phase: 'fail',
        title: `${s.id} didn't start`,
        line: s.error ? errorText(s.error) : "It didn't start.",
        note: s.retry_in_s > 0 ? `You can try again in ${span(Math.ceil(s.retry_in_s))}.` : null,
        retry: s.retry_in_s <= 0,
      }
    case 'stopping':
      return { ...base, phase: 'wait', title: `${s.id} is going to sleep`, line: 'Going to sleep first, then waking up again' }
    case 'unknown':
      return { ...base, phase: 'wait', title: `Checking ${s.id}`, line: "Checking if it's already running" }
    case 'cold':
    case 'starting': {
      const elapsed = s.state === 'starting' ? s.for_s : 0
      const usual = s.expected_s
      const soFar = elapsed < 1 ? 'Just started' : `${span(elapsed)} elapsed so far`
      return {
        ...base,
        phase: 'wind',
        cancel: s.state === 'starting',
        title: `Waking ${s.id}`,
        line: usual ? `${soFar}, usually takes ${span(Math.max(1, Math.round(usual)))}` : soFar,
        // short of full until it really is up
        progress: usual ? Math.min(0.97, elapsed / usual) : null,
        note: s.chosen ? `Starting with ${s.chosen}` : s.node && `Starting on ${s.node}`,
      }
    }
  }
}

const ERRORS: Record<string, string> = {
  exec_failed: "Its start command couldn't be run",
  command_failed: 'Its start command failed',
  command_timeout: 'Its start command took too long',
  request_failed: 'The request to start it failed',
  request_timeout: 'The request to start it got no answer in time',
  container_not_found: 'Its container does not exist',
  process_exited: 'It ended while starting',
  machine_unreachable: 'Its machine did not wake up',
  choose_failed: 'The command that selects its options failed',
  start_timeout: "It started, but wasn't ready in time",
}

function errorText(e: { kind: string; exit_code: number | null }) {
  const text = own(ERRORS, e.kind) ?? `It didn't start: ${e.kind}`
  return e.exit_code != null ? `${text} (exit code ${e.exit_code}).` : `${text}.`
}
