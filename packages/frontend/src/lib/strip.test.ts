import { describe, expect, it } from 'vitest'
import { BLOCKS, BLOCK_S, stripCells, type StripOp } from './strip'

const NOW = 1_000_000
const ago = (min: number) => NOW - min * 60
const op = (kind: 'start' | 'stop', minAgo: number, duration_s: number, extra: Partial<StripOp> = {}): StripOp => ({
  kind,
  started_at: ago(minAgo),
  duration_s,
  outcome: 'ok',
  final_state: kind === 'start' ? 'ready' : 'cold',
  ...extra,
})
// block index holding the moment `min` minutes ago (block 35 is the newest)
const block = (min: number) => Math.floor((ago(min) - (NOW - BLOCKS * BLOCK_S)) / BLOCK_S)

describe('stripCells', () => {
  it('has 36 blocks, oldest first', () => {
    const cells = stripCells({ ops: [], state: 'cold', now: NOW, capped: false })
    expect(cells).toHaveLength(36)
  })

  it('is all off (not managed) for a proxy-only service', () => {
    expect(stripCells({ ops: [], state: null, now: NOW, capped: false })).toEqual(Array(36).fill('off'))
  })

  it('hatches everything before the history when the server start is unknown', () => {
    const cells = stripCells({ ops: [], state: 'cold', now: NOW, capped: false })
    expect(cells.slice(0, 35)).toEqual(Array(35).fill('none'))
    expect(cells[35]).toBe('')
  })

  it('carries the current state back to the server start when nothing happened', () => {
    const cells = stripCells({ ops: [], state: 'ready', now: NOW, since: ago(60), capped: false })
    expect(cells.slice(0, 30)).toEqual(Array(30).fill('none'))
    expect(cells.slice(30)).toEqual(Array(6).fill('on'))
  })

  it('shows asleep before a first start, waking, then awake', () => {
    const cells = stripCells({ ops: [op('start', 125, 30)], state: 'ready', now: NOW, since: ago(200), capped: false })
    expect(cells[block(190)]).toBe('')
    expect(cells[block(124)]).toBe('wake') // the 30 s wake wins its block
    expect(cells[block(100)]).toBe('on')
    expect(cells[35]).toBe('on')
    expect(cells[block(300)]).toBe('none') // before the server started
  })

  it('shows awake before a first stop', () => {
    const cells = stripCells({ ops: [op('stop', 50, 2)], state: 'cold', now: NOW, since: ago(100), capped: false })
    expect(cells[block(80)]).toBe('on')
    expect(cells[block(30)]).toBe('')
  })

  it('marks a failed start red and asleep after it', () => {
    const failed = op('start', 45, 1, { outcome: 'error', final_state: 'failed' })
    const cells = stripCells({ ops: [failed], state: 'failed', now: NOW, since: ago(60), capped: false })
    expect(cells[block(44)]).toBe('bad')
    expect(cells[block(20)]).toBe('')
  })

  it('draws a cancelled start as waking, then whatever it left', () => {
    const cancelled = op('start', 45, 5, { outcome: 'cancelled', final_state: 'cold' })
    const cells = stripCells({ ops: [cancelled], state: 'cold', now: NOW, since: ago(60), capped: false })
    expect(cells[block(44)]).toBe('wake')
    expect(cells[block(20)]).toBe('')
  })

  it('hatches before the first operation when the history is capped', () => {
    const cells = stripCells({ ops: [op('start', 100, 5)], state: 'ready', now: NOW, since: ago(300), capped: true })
    expect(cells[block(200)]).toBe('none')
    expect(cells[block(90)]).toBe('on')
  })

  it('takes operations in any order', () => {
    const ops = [op('start', 30, 10), op('stop', 90, 3), op('start', 150, 10)]
    const a = stripCells({ ops, state: 'ready', now: NOW, since: ago(400), capped: false })
    const b = stripCells({ ops: ops.toReversed(), state: 'ready', now: NOW, since: ago(400), capped: false })
    expect(a).toEqual(b)
    expect(a[block(120)]).toBe('on')
    expect(a[block(60)]).toBe('')
    expect(a[block(29)]).toBe('wake')
  })

  it('shows a start in progress in the newest block', () => {
    const cells = stripCells({ ops: [op('stop', 100, 2)], state: 'starting', now: NOW, since: ago(400), capped: false })
    expect(cells[35]).toBe('wake')
    expect(cells[34]).toBe('')
  })

  it('shows a wake in whichever block it falls in, the newest included', () => {
    const recent = stripCells({ ops: [op('start', 3, 20)], state: 'ready', now: NOW, since: ago(60), capped: false })
    expect(recent[35]).toBe('wake')
    const later = stripCells({ ops: [op('start', 13, 20)], state: 'ready', now: NOW, since: ago(60), capped: false })
    expect(later[34]).toBe('wake')
    expect(later[35]).toBe('on')
  })

  it('keeps a failed start red when a retry in the same block worked', () => {
    const ops = [op('start', 4, 2, { outcome: 'error', final_state: 'failed' }), op('start', 2, 5)]
    expect(stripCells({ ops, state: 'ready', now: NOW, since: ago(60), capped: false })[35]).toBe('bad')
  })

  it('counts a failure that took 0 s', () => {
    const ops = [op('start', 25, 0, { outcome: 'error', final_state: 'failed' })]
    expect(stripCells({ ops, state: 'failed', now: NOW, since: ago(60), capped: false })[block(25)]).toBe('bad')
  })

  it('marks only now as waking for a first start in progress', () => {
    const cells = stripCells({ ops: [], state: 'starting', now: NOW, since: ago(360), capped: false })
    expect(cells.slice(0, 35)).toEqual(Array(35).fill(''))
    expect(cells[35]).toBe('wake')
  })

  it('keeps a failed start red in the newest block', () => {
    const failed = op('start', 2, 1, { outcome: 'error', final_state: 'failed' })
    expect(stripCells({ ops: [failed], state: 'failed', now: NOW, since: ago(60), capped: false })[35]).toBe('bad')
  })

  it('ignores operations older than six hours except for what they leave', () => {
    const cells = stripCells({ ops: [op('start', 500, 10)], state: 'ready', now: NOW, since: ago(600), capped: false })
    expect(cells).toEqual(Array(36).fill('on'))
  })
})
