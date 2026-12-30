import { describe, expect, it } from 'vitest'
import type { OperationRecord } from '../api/client'
// The backend's own limits, read as text: the constants here mirror them.
import eventsStreamPy from '../../../backend/src/hestia/api/events_stream.py?raw'
import historyPy from '../../../backend/src/hestia/services/history.py?raw'
import {
  EMPTY_HISTORY,
  HISTORY_MAX,
  SNAPSHOT_MAX,
  fromSnapshot,
  historyCells,
  mergeHistory,
  opKey,
  recordOperation,
  type Full,
  type History,
} from './history'
import { BLOCKS, BLOCK_S } from './strip'

const NOW = 1_000_000
const ago = (min: number) => NOW - min * 60
const op = (kind: 'start' | 'stop', started_at: number, extra: Partial<OperationRecord> = {}): OperationRecord => ({
  service_id: 'svc',
  kind,
  started_at,
  duration_s: 1,
  outcome: 'ok',
  final_state: kind === 'start' ? 'ready' : 'cold',
  force: false,
  trigger: 'request',
  error: null,
  choice: null,
  ...extra,
})
const starts = (n: number, from = 0) => Array.from({ length: n }, (_, i) => op('start', from + i))
const times = (h: History) => h.ops.map(o => o.started_at)
const loaded = (data: OperationRecord[]): Full => ({ data, isError: false })

/** What a page holds: the stream's cache (live.tsx, via the pure functions) and the full history's query. */
class Page {
  stream: OperationRecord[] | undefined
  full: Full | undefined
  /** The stream's snapshot: the server's last SNAPSHOT_MAX per service, oldest first. Replaces the cache. */
  snapshot(serverOps: OperationRecord[]) {
    this.stream = fromSnapshot(serverOps.slice(-SNAPSHOT_MAX))
    return this
  }
  /** `operation.finished` */
  finished(o: OperationRecord) {
    this.stream = recordOperation(this.stream, o)
    return this
  }
  /** `GET .../operations` answered with the server's ring (oldest first, last HISTORY_MAX). */
  refetch(serverOps: OperationRecord[]) {
    this.full = loaded(serverOps.slice(-HISTORY_MAX))
    return this
  }
  get history() {
    return mergeHistory(this.full, this.stream)
  }
}

describe('limits', () => {
  it('mirror the backend', () => {
    expect(Number(/^HISTORY_LIMIT = (\d+)$/m.exec(historyPy)?.[1])).toBe(HISTORY_MAX)
    expect(Number(/^SNAPSHOT_OPERATIONS = (\d+)$/m.exec(eventsStreamPy)?.[1])).toBe(SNAPSHOT_MAX)
  })
})

describe('mergeHistory', () => {
  it('is empty and not loaded before anything has arrived', () => {
    expect(mergeHistory(undefined, undefined)).toEqual(EMPTY_HISTORY)
  })

  it('shows the stream operations while the full history is still loading', () => {
    const h = mergeHistory({ data: undefined, isError: false }, [op('start', 20), op('stop', 10)])
    expect(times(h)).toEqual([20, 10])
    expect(h.loaded).toBe(false)
  })

  it('merges the two sources newest first, once each', () => {
    const full = [op('start', 10), op('stop', 20), op('start', 30)] // any order
    const h = mergeHistory(loaded(full), [op('start', 40), op('start', 30)]) // 30 is in both
    expect(h.ops.map(o => `${o.kind}@${o.started_at}`)).toEqual(['start@40', 'start@30', 'stop@20', 'start@10'])
    expect(h.loaded).toBe(true)
  })

  it('prefers the stream copy of an operation both sources have', () => {
    const stale = op('start', 5, { outcome: 'cancelled' })
    const fresh = op('start', 5, { outcome: 'ok' })
    expect(mergeHistory(loaded([stale]), [fresh]).ops).toEqual([fresh])
  })

  it('tells a start and a stop at the same moment apart', () => {
    expect(mergeHistory(loaded([op('start', 5)]), [op('stop', 5)]).ops).toHaveLength(2)
  })

  it('keeps HISTORY_MAX and says older ones may be missing once past it', () => {
    const h = mergeHistory(loaded(starts(HISTORY_MAX + 3)), [])
    expect(h.ops).toHaveLength(HISTORY_MAX)
    expect(h.ops[0].started_at).toBe(HISTORY_MAX + 2)
    expect(h.capped).toBe(true)
  })

  it('is capped when the full history is itself full', () => {
    expect(mergeHistory(loaded(starts(HISTORY_MAX)), []).capped).toBe(true)
    expect(mergeHistory(loaded(starts(HISTORY_MAX - 1)), []).capped).toBe(false)
  })

  it('is capped when only the snapshot is in and it is full', () => {
    expect(mergeHistory(undefined, starts(SNAPSHOT_MAX)).capped).toBe(true)
    expect(mergeHistory(undefined, starts(SNAPSHOT_MAX - 1)).capped).toBe(false)
  })

  it('stops going by the snapshot once the full history answered', () => {
    // 12 in the stream, but the server only has those 12: nothing is missing
    expect(mergeHistory(loaded(starts(12)), starts(12)).capped).toBe(false)
  })

  it('counts a merged list past the cap as capped even when neither source is full', () => {
    const h = mergeHistory(loaded(starts(HISTORY_MAX - 1)), starts(3, 1000)) // 3 newer than anything in the REST copy
    expect(h.ops).toHaveLength(HISTORY_MAX)
    expect(h.capped).toBe(true)
  })

  it('reports a failed history load, and still shows what the stream brought', () => {
    const h = mergeHistory({ data: undefined, isError: true }, [op('start', 1)])
    expect(h).toMatchObject({ failed: true, loaded: true })
    expect(h.ops).toHaveLength(1)
  })

  it('is not failed when an older answer is still held', () => {
    expect(mergeHistory({ data: [op('start', 1)], isError: true }, undefined)).toMatchObject({ failed: false, loaded: true })
  })
})

describe('the stream cache', () => {
  it('turns a snapshot (oldest first) into newest first', () => {
    expect(fromSnapshot([op('start', 1), op('stop', 2), op('start', 3)]).map(o => o.started_at)).toEqual([3, 2, 1])
  })

  it('keeps completion order; the merge sorts by start for display', () => {
    let list = fromSnapshot([op('start', 10), op('stop', 20)])
    list = recordOperation(list, op('start', 40))
    list = recordOperation(list, op('stop', 30)) // started before the one that finished first
    expect(list.map(o => o.started_at)).toEqual([30, 40, 20, 10])
    expect(mergeHistory(undefined, list).ops.map(o => o.started_at)).toEqual([40, 30, 20, 10])
  })

  it('drops by completion order, so a clock stepping back keeps new operations', () => {
    let list: OperationRecord[] = []
    for (let i = 0; i < HISTORY_MAX; i++) list = recordOperation(list, op('start', 1000 + i))
    for (let i = 0; i < HISTORY_MAX; i++) list = recordOperation(list, op('start', i)) // clock went back
    expect(list.map(o => o.started_at).toSorted((a, b) => a - b)).toEqual(Array.from({ length: HISTORY_MAX }, (_, i) => i))
  })

  it('ignores a repeated delivery, keeping the latest copy', () => {
    const first = op('start', 10, { outcome: 'error' })
    const again = op('start', 10, { outcome: 'ok' })
    expect(recordOperation([first], again)).toEqual([again])
    expect(recordOperation(recordOperation(undefined, first), first)).toHaveLength(1)
  })

  it('keeps at most HISTORY_MAX, dropping the oldest', () => {
    let list: OperationRecord[] = []
    for (let i = 0; i < HISTORY_MAX + 5; i++) list = recordOperation(list, op('start', i))
    expect(list).toHaveLength(HISTORY_MAX)
    expect(list[0].started_at).toBe(HISTORY_MAX + 4)
    expect(list.at(-1)?.started_at).toBe(5)
    expect(fromSnapshot(starts(HISTORY_MAX + 5))).toHaveLength(HISTORY_MAX)
  })

  it('does not mutate what it was given', () => {
    const list = [op('start', 1)]
    recordOperation(list, op('stop', 2))
    expect(list).toHaveLength(1)
  })

  it('keys an operation by service, kind and start', () => {
    expect(opKey(op('start', 5))).toBe('svc:start:5')
    expect(opKey(op('stop', 5))).not.toBe(opKey(op('start', 5)))
    expect(opKey(op('start', 5, { service_id: 'other' }))).not.toBe(opKey(op('start', 5)))
  })
})

describe('a page across the stream and the REST history', () => {
  // 60 operations on the server, started_at 0..59; the ring holds the last 50.
  const server = starts(60)

  it("snapshot first: the stream's last ten, capped, not loaded", () => {
    const h = new Page().snapshot(server).history
    expect(times(h)).toEqual([59, 58, 57, 56, 55, 54, 53, 52, 51, 50])
    expect(h).toMatchObject({ capped: true, loaded: false, failed: false })
  })

  it('then stream operations, before the REST history is asked for', () => {
    const page = new Page().snapshot(server)
    page.finished(op('stop', 60)).finished(op('start', 61))
    expect(page.history.ops).toHaveLength(12)
    expect(page.history.ops[0].started_at).toBe(61)
    expect(page.history.loaded).toBe(false)
  })

  it('then the REST history overlapping what the stream brought', () => {
    const page = new Page().snapshot(server)
    const more = [op('stop', 60), op('start', 61)]
    more.forEach(o => page.finished(o))
    page.refetch([...server, ...more]) // the refetch the stream's operation.finished triggers
    const h = page.history
    expect(h.ops).toHaveLength(HISTORY_MAX)
    expect(times(h)).toEqual(Array.from({ length: HISTORY_MAX }, (_, i) => 61 - i))
    expect(h).toMatchObject({ capped: true, loaded: true })
    expect(new Set(h.ops.map(opKey)).size).toBe(HISTORY_MAX)
  })

  it('a stale REST answer plus a newer stream operation shows both, once', () => {
    const page = new Page().snapshot(server).refetch(server)
    page.finished(op('start', 60)) // the refetch for it hasn't landed
    expect(page.history.ops).toHaveLength(HISTORY_MAX)
    expect(page.history.ops[0].started_at).toBe(60)
    page.refetch([...server, op('start', 60)])
    expect(times(page.history)).toEqual(Array.from({ length: HISTORY_MAX }, (_, i) => 60 - i))
  })

  it('operations that arrive out of order and twice still give one newest-first list', () => {
    const page = new Page().snapshot([op('start', 10), op('stop', 20)])
    page.finished(op('stop', 40)).finished(op('start', 30)).finished(op('stop', 40)).finished(op('start', 30))
    page.refetch([op('start', 10), op('stop', 20), op('start', 30), op('stop', 40)])
    expect(page.history.ops.map(o => `${o.kind}@${o.started_at}`)).toEqual(['stop@40', 'start@30', 'stop@20', 'start@10'])
    expect(page.history.capped).toBe(false)
  })

  it('a reconnect snapshot replaces the stream copy; the REST copy stays until its refetch', () => {
    const page = new Page().snapshot(server.slice(0, 20)).refetch(server.slice(0, 20))
    page.snapshot(server.slice(0, 25)) // missed 5 while away: the snapshot still overlaps
    expect(page.history.ops[0].started_at).toBe(24)
    expect(page.history.ops).toHaveLength(25)
    page.refetch(server.slice(0, 25))
    expect(page.history.ops).toHaveLength(25)
  })

  it('a reconnect that missed more than the snapshot holds never shows stale REST data as continuous', () => {
    const page = new Page().snapshot(server.slice(0, 20)).refetch(server.slice(0, 20))
    page.snapshot(server) // missed 40 while away: 20..49 are in neither source
    const h = page.history
    expect(h.capped).toBe(true)
    expect(times(h)).toEqual([59, 58, 57, 56, 55, 54, 53, 52, 51, 50]) // nothing from before the gap
    page.refetch(server)
    expect(page.history).toMatchObject({ capped: true, loaded: true })
    expect(page.history.ops).toHaveLength(HISTORY_MAX)
  })

  it('a stream copy older than the REST copy (a server restart before the reconnect) hides nothing', () => {
    const page = new Page().snapshot(server.slice(0, 10))
    page.refetch([op('start', 100)]) // the new server's history, read before the stream is back
    expect(times(page.history)[0]).toBe(100)
  })

  it("a failed REST read leaves the stream's operations and says so", () => {
    const page = new Page().snapshot(server)
    page.full = { data: undefined, isError: true }
    expect(page.history).toMatchObject({ failed: true, loaded: true, capped: true })
    expect(page.history.ops).toHaveLength(SNAPSHOT_MAX)
  })

  it('a short history is complete once the REST answer is in', () => {
    const few = [op('start', 1), op('stop', 2)]
    const page = new Page().snapshot(few)
    expect(page.history.capped).toBe(false)
    expect(page.refetch(few).history).toMatchObject({ capped: false, loaded: true })
  })
})

describe('historyCells', () => {
  // ten operations, alternating start/stop 10 minutes apart, the last a stop 5 minutes ago
  const server = Array.from({ length: 10 }, (_, i) => op(i % 2 ? 'stop' : 'start', ago(95 - 10 * i), { duration_s: 2 }))
  const block = (min: number) => Math.floor((ago(min) - (NOW - BLOCKS * BLOCK_S)) / BLOCK_S)
  const cells = (h: History, since: number | null) => historyCells(h, { state: 'cold', now: NOW, since })

  it('hatches before the first known operation while the history may be truncated', () => {
    const h = new Page().snapshot(server).history // the snapshot is full: older ones may exist
    const c = cells(h, ago(300))
    expect(c[block(150)]).toBe('none')
    expect(c[block(82)]).toBe('on') // awake between the start at 95 and the stop at 85
  })

  it('reaches back to the server start once the full history says nothing is missing', () => {
    const h = new Page().snapshot(server).refetch(server).history
    expect(h.capped).toBe(false)
    const c = cells(h, ago(300))
    expect(c[block(150)]).toBe('') // asleep before the first start
    expect(c[block(330)]).toBe('none') // before the server started (300 min ago)
  })

  it('gives every page the same cells whichever copy of the operations it holds', () => {
    const viaStream = new Page().snapshot(server).history
    const viaBoth = new Page().snapshot(server).refetch(server).history
    const viaRest = mergeHistory(loaded([...server].reverse()), undefined)
    expect(viaStream.ops).toEqual(viaBoth.ops)
    expect(cells(viaBoth, ago(300))).toEqual(cells(viaRest, ago(300)))
  })

  it('is all hatched but now when there is no history and no server start', () => {
    const c = cells(EMPTY_HISTORY, null)
    expect(c.slice(0, 35)).toEqual(Array(35).fill('none'))
    expect(c[35]).toBe('')
  })

  it('is off for a service that is not managed', () => {
    expect(historyCells(EMPTY_HISTORY, { state: null, now: NOW, since: null })).toEqual(Array(36).fill('off'))
  })
})
