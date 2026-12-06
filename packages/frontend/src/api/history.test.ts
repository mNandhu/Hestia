import { describe, expect, it } from 'vitest'
import type { OperationRecord } from './client'
import { HISTORY_MAX } from './live'
import { mergeHistory } from './history'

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
  ...extra,
})

describe('mergeHistory', () => {
  it('is empty and not loaded before anything has arrived', () => {
    expect(mergeHistory(undefined, undefined)).toEqual({ ops: [], capped: false, loaded: false, failed: false })
  })

  it('shows the stream operations while the full history is still loading', () => {
    const h = mergeHistory({ data: undefined, isError: false }, [op('start', 20), op('stop', 10)])
    expect(h.ops.map(o => o.started_at)).toEqual([20, 10])
    expect(h.loaded).toBe(false)
  })

  it('merges the two sources newest first, once each', () => {
    const full = [op('start', 10), op('stop', 20), op('start', 30)] // as the server sends it: oldest first is irrelevant
    const recent = [op('start', 40), op('start', 30)] // 30 is in both
    const h = mergeHistory({ data: full, isError: false }, recent)
    expect(h.ops.map(o => `${o.kind}@${o.started_at}`)).toEqual(['start@40', 'start@30', 'stop@20', 'start@10'])
    expect(h.loaded).toBe(true)
  })

  it('prefers the stream copy of an operation both sources have', () => {
    const stale = op('start', 5, { outcome: 'cancelled' })
    const fresh = op('start', 5, { outcome: 'ok' })
    expect(mergeHistory({ data: [stale], isError: false }, [fresh]).ops).toEqual([fresh])
  })

  it('tells a start and a stop at the same moment apart', () => {
    expect(mergeHistory({ data: [op('start', 5)], isError: false }, [op('stop', 5)]).ops).toHaveLength(2)
  })

  it('keeps HISTORY_MAX and says older ones may be missing once past it', () => {
    const many = Array.from({ length: HISTORY_MAX + 3 }, (_, i) => op('start', i))
    const h = mergeHistory({ data: many, isError: false }, [])
    expect(h.ops).toHaveLength(HISTORY_MAX)
    expect(h.ops[0].started_at).toBe(HISTORY_MAX + 2)
    expect(h.capped).toBe(true)
  })

  it('is capped when the full history is itself full', () => {
    const full = Array.from({ length: HISTORY_MAX }, (_, i) => op('start', i))
    expect(mergeHistory({ data: full, isError: false }, []).capped).toBe(true)
    expect(mergeHistory({ data: full.slice(1), isError: false }, []).capped).toBe(false)
  })

  it('is capped when only the snapshot (10) is in and it is full', () => {
    const ten = Array.from({ length: 10 }, (_, i) => op('start', i))
    expect(mergeHistory(undefined, ten).capped).toBe(true)
    expect(mergeHistory(undefined, ten.slice(1)).capped).toBe(false)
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
