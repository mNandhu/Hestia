// Start, stop and restart (D23/D24). The API waits for the outcome (bounded): 200 with `ok`, or `ok: false`
// and `error` when it failed; 202 `pending` when it's still going. Stop and restart with requests in flight
// or queued ask first: drain (the default) or force. While a stop waits (`draining`: requests in flight or
// open websockets), the button of the action that waits becomes "Stop now" / "Restart now": a forced stop
// that skips the wait and closes the sockets. Nothing here touches the service list: the stream
// brings the new state. Runs are mutations in the shared cache, so a button keeps its loader (and the toast
// still comes) after you navigate away, but not after you sign out: a run belongs to the session that started
// it (`sessionEpoch`), and the next session starts with no runs, locks or toasts of the last one.
// A stop while the service is starting cancels the start (D42), and another node or argument begins it again: those
// go past the start that is still running here, so they are locked apart from it (`cancel`).
// "Keep off" (D34) is a stop with `hold`: requests don't start the service until it's started or resumed.
import { useMutation, useMutationState } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { ApiError, api, unwrap, type Schemas, type ServiceView } from '../api/client'
import { useConnection, type LiveService } from '../api/liveState'
import { keys, queryClient, sessionEpoch } from '../api/query'
import { can, canChange, canHold, managed, plural, secs, type Action } from '../lib/state'
import { errorLine } from '../lib/look'
import { useDialog } from '../ui/dialogContext'
import { useToast } from '../ui/toastContext'

// `now`: a "Stop now" / "Restart now" override of a waiting stop, locked apart from the run it overrides.
type Vars = { id: string; action: Action; force: boolean; epoch: number; now?: boolean; cancel?: boolean; hold?: boolean; change?: Change }
/** Another node, or a value for one argument. */
type Change = { node: string } | { argument: string; value: string }
type Result = Schemas['OperationResultView']

// Services with an action asked for or running, taken synchronously before the confirm and the POST: two quick
// presses (or a key and a click) can't both get through before the pending state renders. Keyed by session
// too, so a run left over from a session that ended can't hold the lock in the next one.
const locked = new Set<string>()
const lock = (epoch: number, id: string, apart = '') => `${epoch}:${id}${apart}`
const apart = (v: Pick<Vars, 'action' | 'now' | 'cancel'>) => (v.now ? ':now' : v.cancel ? `:cancel-${v.action}` : '')

const latest = (id: string) => queryClient.getQueryData<LiveService[]>(keys.services)?.find(x => x.id === id)

function call({ id, action, force, hold, change }: Vars): Promise<Result> {
  const path = { service_id: id }
  if (action === 'start') return unwrap(api.POST('/api/v1/services/{service_id}/start', { params: { path } }))
  if (action === 'stop') return unwrap(api.POST('/api/v1/services/{service_id}/stop', { params: { path, query: { force, hold } } }))
  return unwrap(api.POST('/api/v1/services/{service_id}/restart', {
    params: { path, query: { force, node: change && 'node' in change ? change.node : undefined } },
    body: change && 'argument' in change ? { arguments: { [change.argument]: change.value } } : undefined,
  }))
}

const DONE = { start: 'woke up', stop: 'went to sleep', restart: 'restarted' } as const
const STILL = { start: 'Still waking', stop: 'Still putting', restart: 'Still restarting' } as const

function outcome(r: Result, { id, action, hold, change }: Vars): string {
  if (hold && r.ok) return `${id} is kept off`
  if (r.pending) return action === 'stop' ? `${STILL.stop} ${id} to sleep. The page updates when it's done.` : `${STILL[action]} ${id}. The page updates when it's done.`
  if (r.ok && change) return `${id} restarted ${'node' in change ? 'on' : 'with'} ${changeText(r.service, change)} in ${secs(r.duration_s)}`
  if (r.ok) return action === 'stop' ? `${id} ${DONE.stop}` : `${id} ${DONE[action]} in ${secs(r.duration_s)}`
  return `${id} didn't ${action}: ${r.error ? errorLine(r.error) : 'it failed'}`
}

const labelOf = (s: ServiceView, name: string) => s.arguments.find(a => a.name === name)?.label ?? name
/** "compute2", "GPU 1". */
const changeText = (s: ServiceView, c: Change) => ('node' in c ? c.node : `${labelOf(s, c.argument)} ${c.value}`)
/** What the change replaces. */
const current = (s: ServiceView, c: Change) => ('node' in c ? s.node : s.arguments.find(a => a.name === c.argument)?.value)
const locks = (s: ServiceView, c: Change) => ('node' in c ? s.node_locked : s.arguments_locked)

export function useControl() {
  const conn = useConnection()
  const ask = useDialog()
  const toast = useToast()
  const connNow = useRef(conn) // the connection as it is after the confirm, not when it opened
  useEffect(() => {
    connNow.current = conn
  })
  // Callbacks here belong to the mutation itself, so they still run after the page unmounts; not after
  // signing out, though (the outcome belongs to the session that asked: compare its epoch, not whether
  // someone is signed in now, which a new session would satisfy).
  const m = useMutation({
    mutationKey: keys.control,
    mutationFn: call,
    onSuccess: (r, v) => v.epoch === sessionEpoch() && toast(outcome(r, v)),
    onError: (e, v) => {
      // The stop that cancelled it says so.
      if (v.epoch !== sessionEpoch() || (e instanceof ApiError && e.kind === 'start_cancelled')) return
      toast(e instanceof ApiError ? `${v.id}: ${e.kind}: ${e.message}` : `${v.id}: ${e.message}`)
    },
    onSettled: (_r, _e, v) => locked.delete(lock(v.epoch, v.id, apart(v))),
  })
  // endSession() removes the runs of the session that ended from the cache, so these are all this session's.
  const pending = useMutationState({ filters: { mutationKey: keys.control, status: 'pending' }, select: x => x.state.variables as Vars })
  const resuming = useMutation({
    mutationFn: ({ id }: { id: string; epoch: number }) =>
      unwrap(api.POST('/api/v1/services/{service_id}/resume', { params: { path: { service_id: id } } })),
    onSuccess: (_r, v) => v.epoch === sessionEpoch() && toast(`${v.id} wakes on the next request`),
    onError: (e, v) => v.epoch === sessionEpoch() && toast(e instanceof ApiError ? `${v.id}: ${e.kind}: ${e.message}` : `${v.id}: ${e.message}`),
  })
  const choosing = useMutation({
    mutationFn: ({ id, change }: { id: string; change: Change; epoch: number }) => {
      const params = { path: { service_id: id } }
      return unwrap('node' in change
        ? api.PUT('/api/v1/services/{service_id}/node', { params, body: { node: change.node } })
        : api.PUT('/api/v1/services/{service_id}/arguments', { params, body: { arguments: { [change.argument]: change.value } } }))
    },
    onSuccess: (r, v) => v.epoch === sessionEpoch() && toast(`${v.id} starts ${'node' in v.change ? 'on' : 'with'} ${changeText(r, v.change)} from now on`),
    onError: (e, v) => v.epoch === sessionEpoch() && toast(e instanceof ApiError ? `${v.id}: ${e.kind}: ${e.message}` : `${v.id}: ${e.message}`),
  })
  const running = (id: string, action?: Action, now?: boolean) =>
    pending.some(p => p.id === id && (!action || p.action === action) && (now === undefined || !!p.now === now))

  /** Whether a run that is still going keeps this action from being taken. */
  const taken = (s: ServiceView, a: Action) =>
    cancels(s, a) ? running(s.id, 'stop') || pending.some(p => p.id === s.id && p.cancel && p.action === a) : running(s.id)

  /** Whether the action's button is enabled. */
  const enabled = (s: ServiceView, a: Action) =>
    conn === 'live' && (overrides(s, a) ? !running(s.id, a, true) : can(s, a) && !taken(s, a))

  /** Whether the button shows a loader: the override's own run, or the run it would override. */
  const busy = (s: ServiceView, a: Action) => (overrides(s, a) ? running(s.id, a, true) : running(s.id, a))

  /** Skip a waiting stop: open sockets are closed, requests in flight may break. */
  async function forceNow(s: ServiceView, action: Action) {
    const epoch = sessionEpoch()
    const held = lock(epoch, s.id, ':now')
    if (locked.has(held) || running(s.id, action, true)) return
    locked.add(held)
    let sent = false
    try {
      const choice = await ask(forceQuestion(s, action))
      if (!choice || epoch !== sessionEpoch()) return
      const now = latest(s.id)
      if (connNow.current !== 'live' || now?.draining !== action) return // it stopped waiting meanwhile
      m.mutate({ id: s.id, action, force: true, epoch, now: true })
      sent = true // onSettled unlocks
    } finally {
      if (!sent) locked.delete(held)
    }
  }

  async function run(s: ServiceView, action: Action, hold = false, change?: Change) {
    const allowed = (x: ServiceView) => (change ? canChange(x) && locks(x, change) && current(x, change) === current(s, change) : hold ? canHold(x) : can(x, action))
    const epoch = sessionEpoch()
    const cancel = cancels(s, action)
    const held = lock(epoch, s.id, apart({ action, cancel }))
    if (conn === 'live' && !hold && !change && overrides(s, action)) return forceNow(s, action)
    if (conn !== 'live' || taken(s, action) || locked.has(held)) return
    if (!managed(s)) {
      toast(`${s.id} is not managed: Hestia doesn't start or stop it`)
      return
    }
    if (!allowed(s)) {
      toast(cant(s, action))
      return
    }
    locked.add(held)
    let force = false, sent = false
    try {
      // Moving always asks: a slip in the list would end what runs there.
      if (action !== 'start' && (change || s.in_flight + s.waiting > 0)) {
        const choice = await ask(drainQuestion(s, action, hold, change))
        if (!choice) return
        force = choice === 'force'
        // The world may have moved on while the question was open: check again against now. The session may have
        // ended meanwhile: then the answer belongs to nobody.
        if (epoch !== sessionEpoch()) return
        const now = latest(s.id)
        if (connNow.current !== 'live' || !now || !allowed(now)) {
          if (connNow.current === 'live' && now) toast(cant(now, action))
          return
        }
      }
      m.mutate({ id: s.id, action, force, epoch, cancel, hold, change })
      sent = true // onSettled unlocks
    } finally {
      if (!sent) locked.delete(held)
    }
  }

  /** An action button's props. Unavailable actions are `aria-disabled`, not `disabled`: the button keeps
   * keyboard focus while its action runs and after it lands (a disabled button drops focus to the page). */
  const button = (s: ServiceView, a: Action, className: string) => ({
    className: `${className}${busy(s, a) ? ' busy' : ''}`,
    'aria-disabled': !enabled(s, a),
    onClick: () => {
      if (enabled(s, a)) void run(s, a)
    },
  })

  /** "Keep off", or "Resume" while it's kept off. */
  const holdOff = (s: ServiceView) => {
    const on = conn === 'live' && !taken(s, 'stop') && !resuming.isPending && (s.held || canHold(s))
    return {
      'aria-disabled': !on,
      onClick: () => {
        if (!on) return
        if (s.held) resuming.mutate({ id: s.id, epoch: sessionEpoch() })
        else void run(s, 'stop', true)
      },
    }
  }

  /** The node (D40) and the arguments (D41): a service that is down uses the choice from its next start on, one
   * that is up, or starting, is restarted with it. */
  const choices = (s: ServiceView) => ({
    disabled: conn !== 'live' || taken(s, 'restart') || choosing.isPending || !canChange(s),
    choose: (change: Change) => {
      const now = current(s, change)
      if (now === undefined || now === ('node' in change ? change.node : change.value)) return
      if (locks(s, change)) void run(s, 'restart', false, change)
      else choosing.mutate({ id: s.id, change, epoch: sessionEpoch() })
    },
  })

  return { choices, run, running, busy, enabled, label: labelFor, button, holdOff }
}

function cant(s: ServiceView, action: Action): string {
  if (action === 'start' && s.state === 'ready') return `${s.id} is already awake`
  if (action !== 'start' && s.state === 'cold') return `${s.id} is already asleep`
  return `${s.id} can't ${action} right now`
}

/** Stop or restart with requests around: drain (the requests in flight finish first) or force. Queued requests
 * aren't drained: they keep waiting, and wake it again once it's down. */
function drainQuestion(s: ServiceView, action: Exclude<Action, 'start'>, hold: boolean, change?: Change) {
  const verb = action === 'stop' ? 'Stop' : 'Restart'
  const requests = s.in_flight - s.open_sockets
  const what = listed([
    s.open_sockets && plural(s.open_sockets, 'open socket'),
    requests && `${plural(requests, 'request')} in flight`,
    s.waiting && `${s.waiting} queued`,
  ])
  // Sockets (a browser tab, a client's live connection) stay open until someone closes them.
  const sockets = s.open_sockets
    ? ` Open sockets don't end on their own: a stop that waits shows "Waiting for sockets to close" until they do, and you can still ${action} it now from there.`
    : ''
  const flight = s.in_flight && !s.open_sockets ? ` Hestia lets the ${s.in_flight === 1 ? 'one' : 'ones'} in flight finish first, unless you ${action} it now.` : ''
  const starting = s.state === 'starting'
  const queued = s.waiting && action === 'stop' ? (hold || starting ? ' Queued requests are refused.' : ' Queued requests keep waiting and wake it again.') : ''
  const until = s.open_sockets && requests ? 'they end' : s.open_sockets ? 'they close' : 'they finish'
  return {
    text: `${verb} *${s.id}*${change ? ` ${'node' in change ? 'on' : 'with'} *${changeText(s, change)}*` : ''}${hold ? ' and keep it off' : ''}?${change ? ` It is ${starting ? 'starting' : 'running'} ${'node' in change ? `on ${s.node}` : `with ${current(s, change)}`}.` : ''}${what && ` It has ${what}.`}${sockets}${flight}${queued}`,
    buttons: [
      { label: s.in_flight ? `${verb} when ${until}` : verb, value: 'drain', primary: true },
      ...(s.in_flight ? [{ label: `${verb} now`, value: 'force' }] : []),
      { label: 'Cancel', value: null, quiet: true },
    ],
  }
}

/** Skipping a stop that waits. */
function forceQuestion(s: ServiceView, action: Action) {
  const verb = action === 'restart' ? 'Restart' : 'Stop'
  const requests = s.in_flight - s.open_sockets
  const sockets = s.open_sockets ? ` This closes ${s.open_sockets === 1 ? 'its open socket' : `its ${s.open_sockets} open sockets`}.` : ''
  const flight = requests ? ` ${plural(requests, 'request')} in flight may break.` : ''
  return {
    text: `${verb} *${s.id}* now?${sockets}${flight}`,
    buttons: [
      { label: `${verb} now`, value: 'force', primary: true },
      { label: 'Keep waiting', value: null, quiet: true },
    ],
  }
}

/** "a", "a and b", "a, b and c" (falsy parts left out). */
export function listed(parts: (string | number | false | null | undefined)[]): string {
  const xs = parts.filter((x): x is string => typeof x === 'string' && x !== '')
  return xs.length < 2 ? (xs[0] ?? '') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`
}

/** Whether the action cancels a start in progress. */
const cancels = (s: ServiceView, a: Action) => s.state === 'starting' && a !== 'start'

/** Whether the action's button is the override of a waiting stop: the server names the action that waits. */
export const overrides = (s: ServiceView, a: Action) => s.draining === a

/** A button's label: "Stop now" / "Restart now" while that action's stop waits. */
export const labelFor = (s: ServiceView, a: Action) => (overrides(s, a) ? `${title(a)} now` : title(a))

export const ACTIONS: Action[] = ['start', 'stop', 'restart']
export function title(a: Action) {
  return a[0].toUpperCase() + a.slice(1)
}
