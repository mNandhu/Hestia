// Start, stop and restart (D23/D24). The API waits for the outcome (bounded): 200 with `ok`, or `ok: false`
// and `error` when it failed; 202 `pending` when it's still going. Stop and restart with requests in flight
// or queued ask first: drain (the default) or force. Nothing here touches the service list: the stream
// brings the new state. Runs are mutations in the shared cache, so a button keeps its loader (and the toast
// still comes) after you navigate away.
import { useMutation, useMutationState } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { ApiError, api, unwrap, type Schemas, type ServiceView } from '../api/client'
import { useConnection, type LiveService } from '../api/live'
import { keys, queryClient } from '../api/query'
import { can, managed, plural, secs, type Action } from '../lib/state'
import { errorLine } from '../lib/look'
import { Loader } from '../pixel/sprites'
import { useDialog } from '../ui/dialog'
import { Icon, type IconName } from '../ui/icon'
import { useToast } from '../ui/toast'

type Vars = { id: string; action: Action; force: boolean }
type Result = Schemas['OperationResultView']

const KEY = ['control'] as const

// Services with an action asked for or running, taken synchronously before the confirm and the POST: two quick
// presses (or a key and a click) can't both get through before the pending state renders.
const locked = new Set<string>()

const signedIn = () => !!queryClient.getQueryData(keys.session)
const latest = (id: string) => queryClient.getQueryData<LiveService[]>(keys.services)?.find(x => x.id === id)

function call({ id, action, force }: Vars): Promise<Result> {
  const path = { service_id: id }
  if (action === 'start') return unwrap(api.POST('/api/v1/services/{service_id}/start', { params: { path } }))
  if (action === 'stop') return unwrap(api.POST('/api/v1/services/{service_id}/stop', { params: { path, query: { force } } }))
  return unwrap(api.POST('/api/v1/services/{service_id}/restart', { params: { path, query: { force } } }))
}

const DONE = { start: 'woke up', stop: 'went to sleep', restart: 'restarted' } as const
const STILL = { start: 'Still waking', stop: 'Still putting', restart: 'Still restarting' } as const

function outcome(r: Result, { id, action }: Vars): string {
  if (r.pending) return action === 'stop' ? `${STILL.stop} ${id} to sleep. The page updates when it's done.` : `${STILL[action]} ${id}. The page updates when it's done.`
  if (r.ok) return action === 'stop' ? `${id} ${DONE.stop}` : `${id} ${DONE[action]} in ${secs(r.duration_s)}`
  return `${id} didn't ${action}: ${r.error ? errorLine(r.error) : 'it failed'}`
}

export function useControl() {
  const conn = useConnection()
  const ask = useDialog()
  const toast = useToast()
  const connNow = useRef(conn) // the connection as it is after the confirm, not when it opened
  useEffect(() => {
    connNow.current = conn
  })
  // Callbacks here belong to the mutation itself, so they still run after the page unmounts; not after
  // signing out, though (the outcome belongs to the session that asked).
  const m = useMutation({
    mutationKey: KEY,
    mutationFn: call,
    onSuccess: (r, v) => signedIn() && toast(outcome(r, v)),
    onError: (e, v) => signedIn() && toast(e instanceof ApiError ? `${v.id}: ${e.kind}: ${e.message}` : `${v.id}: ${e.message}`),
    onSettled: (_r, _e, v) => locked.delete(v.id),
  })
  const pending = useMutationState({ filters: { mutationKey: KEY, status: 'pending' }, select: x => x.state.variables as Vars })
  const running = (id: string, action?: Action) => pending.some(p => p.id === id && (!action || p.action === action))

  /** Whether the action's button is enabled. */
  const enabled = (s: ServiceView, a: Action) => conn === 'live' && can(s, a) && !running(s.id)

  async function run(s: ServiceView, action: Action) {
    if (conn !== 'live' || running(s.id) || locked.has(s.id)) return
    if (!managed(s)) {
      toast(`${s.id} is proxy-only: Hestia doesn't start or stop it`)
      return
    }
    if (!can(s, action)) {
      toast(cant(s, action))
      return
    }
    locked.add(s.id)
    let force = false, sent = false
    try {
      if (action !== 'start' && s.in_flight + s.waiting > 0) {
        const choice = await ask(drainQuestion(s, action))
        if (!choice) return
        force = choice === 'force'
        // The world may have moved on while the question was open: check again against now.
        const now = latest(s.id)
        if (connNow.current !== 'live' || !now || !can(now, action)) {
          if (connNow.current === 'live' && now) toast(cant(now, action))
          return
        }
      }
      m.mutate({ id: s.id, action, force })
      sent = true // onSettled unlocks
    } finally {
      if (!sent) locked.delete(s.id)
    }
  }

  /** An action button's props. Unavailable actions are `aria-disabled`, not `disabled`: the button keeps
   * keyboard focus while its action runs and after it lands (a disabled button drops focus to the page). */
  const button = (s: ServiceView, a: Action, className: string) => ({
    className: `${className}${running(s.id, a) ? ' busy' : ''}`,
    'aria-disabled': !enabled(s, a),
    onClick: () => {
      if (enabled(s, a)) void run(s, a)
    },
  })

  return { run, running, enabled, button }
}

function cant(s: ServiceView, action: Action): string {
  if (action === 'start' && s.state === 'ready') return `${s.id} is already awake`
  if (action !== 'start' && s.state === 'cold') return `${s.id} is already asleep`
  return `${s.id} can't ${action} right now`
}

/** Stop or restart with requests around: drain (the requests in flight finish first) or force. Queued requests
 * aren't drained: they keep waiting, and wake it again once it's down. */
function drainQuestion(s: ServiceView, action: Exclude<Action, 'start'>) {
  const verb = action === 'stop' ? 'Stop' : 'Restart'
  const what = [s.in_flight && `${plural(s.in_flight, 'request')} in flight`, s.waiting && `${s.waiting} queued`].filter(Boolean).join(' and ')
  const flight = s.in_flight ? ` Hestia lets the ${s.in_flight === 1 ? 'one' : 'ones'} in flight finish first, unless you ${action} it now.` : ''
  const queued = s.waiting && action === 'stop' ? ` Queued requests keep waiting and wake it again.` : ''
  return {
    text: `${verb} *${s.id}*? It has ${what}.${flight}${queued}`,
    buttons: [
      { label: s.in_flight ? `${verb} when they finish` : verb, value: 'drain', primary: true },
      ...(s.in_flight ? [{ label: `${verb} now`, value: 'force' }] : []),
      { label: 'Cancel', value: null, quiet: true },
    ],
  }
}

const ICON: Record<Action, IconName> = { start: 'play', stop: 'stop', restart: 'restart' }
export const ACTIONS: Action[] = ['start', 'stop', 'restart']
export const title = (a: Action) => a[0].toUpperCase() + a.slice(1)

/** The action's icon, or the loader while it runs. */
export function ActionIcon({ action, busy }: { action: Action; busy: boolean }) {
  return busy ? <Loader cell={3} reverse={action === 'stop'} /> : <Icon name={ICON[action]} />
}
