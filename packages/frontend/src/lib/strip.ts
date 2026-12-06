// The "last 6 hours" strip: 36 blocks of 10 minutes, oldest first, worked out from a service's finished
// starts and stops plus its current state. The history is in memory on the server (lost on restart, last
// HISTORY_MAX per service), so time it doesn't cover is hatched ("no history"), never guessed as asleep.
import type { LifecycleState, OperationRecord } from '../api/client'

/** on = awake, wake = waking, bad = a failed start, '' = asleep, none = no history, off = not managed. */
export type Cell = 'on' | 'wake' | 'bad' | '' | 'none' | 'off'

export const BLOCKS = 36
export const BLOCK_S = 600

export type StripOp = Pick<OperationRecord, 'kind' | 'started_at' | 'duration_s' | 'outcome' | 'final_state'>

export type StripInput = {
  /** Finished operations, any order. */
  ops: readonly StripOp[]
  /** The current state (`null`: driver `none`, not managed). */
  state: LifecycleState | null
  /** Now, unix seconds. */
  now: number
  /** When the server started (unix seconds), if known: an uncapped history reaches back to it. */
  since?: number | null
  /** The history may be missing older operations (the server keeps HISTORY_MAX, the stream snapshot SNAPSHOT_MAX: lib/history.ts): nothing
   * before its first operation is known. */
  capped: boolean
}

type Seg = { from: number; to: number; cell: Exclude<Cell, 'none' | 'off'> }

// When one block holds several states, the rarer, more telling one shows: a 4 s wake isn't lost in 10 min.
const RANK: Record<Cell, number> = { bad: 4, wake: 3, on: 2, '': 1, none: 0, off: 0 }

/** What a settled state looks like on the strip; `null` when it says nothing (unknown). */
function settled(state: LifecycleState | null): Seg['cell'] | null {
  switch (state) {
    case 'ready': case 'stopping': case null: return 'on'
    case 'starting': return 'wake'
    case 'cold': case 'failed': return ''
    default: return null
  }
}

/** What it was before the current state, when no operation says: a start in progress (not recorded until it
 * ends) was asleep before, a stop in progress awake. The transition itself only marks "now". */
function before(state: LifecycleState | null): Seg['cell'] | null {
  if (state === 'starting') return ''
  if (state === 'stopping') return 'on'
  return settled(state)
}

/** While an operation runs: a start is waking (or failing), a stop still serves until it's done. */
const during = (o: StripOp): Seg['cell'] =>
  o.kind === 'stop' ? 'on' : o.outcome === 'error' ? 'bad' : 'wake'

export function stripCells({ ops, state, now, since = null, capped }: StripInput): Cell[] {
  const end = now, begin = now - BLOCKS * BLOCK_S
  const segs: Seg[] = []
  const add = (from: number, to: number, cell: Seg['cell'] | null) => {
    if (cell !== null && to > from) segs.push({ from, to, cell })
  }

  // Proxied only: Hestia never starts or stops it and doesn't watch it, so it has nothing to show.
  if (state === null) return Array<Cell>(BLOCKS).fill('off')
  const list = ops.toSorted((a, b) => a.started_at - b.started_at)
  const first = list[0]
  const known = since != null && !capped ? Math.min(since, first?.started_at ?? since) : first?.started_at ?? end

  if (!first) add(known, end, before(state)) // nothing happened since the server started: still as it was
  else {
    // Before the first operation it was in the state that operation left: asleep before a start, awake before a stop.
    add(known, first.started_at, first.kind === 'start' ? '' : 'on')
    list.forEach((o, i) => {
      const done = o.started_at + o.duration_s
      add(o.started_at, Math.max(done, o.started_at + 1), during(o)) // a 0 s failure still counts
      add(done, list[i + 1]?.started_at ?? end, settled(o.final_state))
    })
  }
  add(end - 1, end, settled(state)) // the current state is known, even with no history at all
  // Every block, the newest included, shows its most telling state (RANK): a failed start isn't hidden by a
  // retry that worked a minute later.
  return Array.from({ length: BLOCKS }, (_, i) => {
    const from = begin + i * BLOCK_S, to = from + BLOCK_S
    let cell: Cell = 'none'
    for (const s of segs) if (s.from < to && s.to > from && RANK[s.cell] > RANK[cell]) cell = s.cell
    return cell
  })
}
