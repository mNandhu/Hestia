import { describe, expect, it } from 'vitest'
import { READY_MS, STALLED_MS, view, type WakeStatus } from './model'

const s = (over: Partial<WakeStatus>): WakeStatus => ({ id: 'comfyui', state: 'cold', for_s: 0, expected_s: null, error: null, retry_in_s: 0, waking: true, ...over })

describe('wake view', () => {
  it('measures a start against the last one', () => {
    const v = view(s({ state: 'starting', for_s: 30, expected_s: 60 }))
    expect(v.title).toBe('Waking comfyui')
    expect(v.line).toBe('0:30 so far. Last time it took 1:00.')
    expect(v.progress).toBe(0.5)
    expect(v.mood).toBe('busy')
    expect(v.reloadAfterMs).toBeNull()
  })

  it('never shows a start as done before it is', () => {
    expect(view(s({ state: 'starting', for_s: 600, expected_s: 60 })).progress).toBe(0.97)
    expect(view(s({ state: 'starting', for_s: 600, expected_s: 60 })).speech).toContain('slower than last time')
  })

  it('has no bar without a past start', () => {
    const v = view(s({ state: 'starting', for_s: 5 }))
    expect(v.progress).toBeNull()
    expect(v.line).toBe("0:05 so far. This page opens it when it's ready.")
  })

  it('reloads once ready, or for a service it does not manage', () => {
    expect(view(s({ state: 'ready' })).reloadAfterMs).toBe(READY_MS)
    expect(view(s({ state: null })).reloadAfterMs).toBe(READY_MS)
  })

  it('names a failure by kind and exit code, and offers a retry once the backoff ends', () => {
    const waiting = view(s({ state: 'failed', error: { kind: 'command_failed', exit_code: 1 }, retry_in_s: 42 }))
    expect(waiting.line).toBe('command_failed, exit 1. Trying again is possible in 42s.')
    expect(waiting.retry).toBe(false)
    expect(waiting.mood).toBe('alarmed')
    expect(view(s({ state: 'failed', error: { kind: 'start_timeout', exit_code: null } })).retry).toBe(true)
  })

  it('loads the page again when nothing is waking it, which wakes it', () => {
    expect(view(s({ state: 'cold', waking: false })).reloadAfterMs).toBe(STALLED_MS)
    expect(view(s({ state: 'unknown', waking: false })).reloadAfterMs).toBe(STALLED_MS)
    expect(view(s({ state: 'starting', waking: false })).reloadAfterMs).toBeNull()
    expect(view(s({ state: 'failed', waking: false })).reloadAfterMs).toBeNull()
  })
})
