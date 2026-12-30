import { describe, expect, it } from 'vitest'
import { pickedStatus, READY_MS, STALLED_MS, span, view, type WakeStatus } from './model'
import { layoutName } from './nameLayout'

const s = (over: Partial<WakeStatus>): WakeStatus => ({ id: 'comfyui', state: 'cold', held: false, for_s: 0, expected_s: null, error: null, retry_in_s: 0, waking: true, node: null, nodes: null, arguments: null, options: null, chosen: null, cancelled: false, ...over })

describe('wake view', () => {
  it('measures a start against how long it usually takes', () => {
    const v = view(s({ state: 'starting', for_s: 4.6, expected_s: 5.1 }))
    expect(v.title).toBe('Waking comfyui')
    expect(v.line).toBe('4s elapsed so far, usually takes 5s')
    expect(v.phase).toBe('wind')
    expect(view(s({ state: 'starting', for_s: 30, expected_s: 60 })).progress).toBe(0.5)
    expect(v.reloadAfterMs).toBeNull()
    expect(view(s({ expected_s: 90 })).line).toBe('Just started, usually takes 1m 30s')
  })

  it('writes durations plainly, dropping seconds from ten minutes up', () => {
    expect([0, 59.9, 60, 65, 599, 600, 755, 3599, 3600, 3900].map(span)).toEqual(['0s', '59s', '1m', '1m 05s', '9m 59s', '10m', '12m', '59m', '1h', '1h 05m'])
  })

  it('never shows a start as done before it is', () => {
    expect(view(s({ state: 'starting', for_s: 600, expected_s: 60 })).progress).toBe(0.97)
  })

  it('only counts up without a past start', () => {
    const v = view(s({ state: 'starting', for_s: 5 }))
    expect(v.progress).toBeNull()
    expect(v.line).toBe('5s elapsed so far')
  })

  it('reloads once ready, or for a service it does not manage', () => {
    expect(view(s({ state: 'ready' })).reloadAfterMs).toBe(READY_MS)
    expect(view(s({ state: null })).reloadAfterMs).toBe(READY_MS)
    expect(view(s({ state: 'ready' })).line).toBe('Opening it now.')
    expect(view(s({ state: 'ready' }), 65).line).toBe('Took 1m 05s. Opening it now.')
  })

  it('says why a start failed, and offers a retry once the backoff ends', () => {
    const waiting = view(s({ state: 'failed', error: { kind: 'command_failed', exit_code: 1 }, retry_in_s: 42 }))
    expect(waiting.line).toBe('Its start command failed (exit code 1).')
    expect(waiting.note).toBe('You can try again in 42s.')
    expect(waiting.retry).toBe(false)
    expect(waiting.phase).toBe('fail')
    expect(view(s({ state: 'failed', error: { kind: 'start_timeout', exit_code: null } })).retry).toBe(true)
    expect(view(s({ state: 'failed', error: { kind: 'constructor', exit_code: null } })).line).toBe("It didn't start: constructor.")
  })

  it('loads the page again when nothing is waking it, which wakes it', () => {
    expect(view(s({ state: 'cold', waking: false })).reloadAfterMs).toBe(STALLED_MS)
    expect(view(s({ state: 'unknown', waking: false })).reloadAfterMs).toBe(STALLED_MS)
    expect(view(s({ state: 'starting', waking: false })).reloadAfterMs).toBeNull()
    expect(view(s({ state: 'failed', waking: false })).reloadAfterMs).toBeNull()
  })
})

describe('the name on the page', () => {
  it('is big when it fits, smaller when long, and wraps at its dashes', () => {
    expect(layoutName('comfyui', 160)).toMatchObject({ z: 2, lines: [{}] })
    expect(layoutName('stable-diffusion-webui', 160)).toMatchObject({ z: 1, lines: [{}] })
    expect(layoutName('stable-diffusion-webui', 115).lines).toHaveLength(2)
    for (const l of layoutName('a'.repeat(63), 115).lines) expect(l.w).toBeLessThanOrEqual(107)
  })
})

describe('a service that is kept off', () => {
  it('says so and does not load the page again', () => {
    for (const state of ['cold', 'failed'] as const) {
      const v = view(s({ state, held: true, waking: false }))
      expect(v.title).toBe('comfyui is kept off')
      expect(v.reloadAfterMs).toBeNull()
      expect(v.retry).toBe(false)
    }
  })

  it('still opens while it is up', () => {
    expect(view(s({ state: 'ready', held: true })).reloadAfterMs).toBe(READY_MS)
  })
})

describe('a start that was stopped', () => {
  it('can be cancelled only while it is starting', () => {
    expect(view(s({ state: 'starting' })).cancel).toBe(true)
    for (const state of ['cold', 'ready', 'stopping', 'failed', 'unknown'] as const) expect(view(s({ state })).cancel).toBe(false)
  })

  it('stays down until someone asks', () => {
    const v = view(s({ state: 'cold', cancelled: true, waking: false }))
    expect(v).toMatchObject({ title: 'comfyui was stopped', retry: true, reloadAfterMs: null })
    expect(view(s({ state: 'stopping', cancelled: true })).line).toBe('The start was cancelled')
    // woken again meanwhile
    expect(view(s({ state: 'cold', cancelled: true, waking: true })).title).toBe('Waking comfyui')
  })
})

describe('choosing arguments', () => {
  const gpu = { name: 'gpu', label: 'GPU', value: '1', choices: ['0', '1'] }
  const asking = { arguments: [gpu], waking: false }

  it('offers them with Start, and shows what was selected', () => {
    const v = view(s({ state: 'cold', ...asking }), null, { gpu: '0' })
    expect(v).toMatchObject({ title: 'Select options for comfyui', nodes: null, start: { disabled: false }, reloadAfterMs: null, note: null })
    expect(v.arguments).toEqual([{ ...gpu, value: '0' }])
  })

  it('holds back only the choice that is backing off', () => {
    const failed = s({ state: 'failed', error: { kind: 'command_failed', exit_code: 1 }, retry_in_s: 9, ...asking })
    expect(view(failed)).toMatchObject({ start: { disabled: true }, note: 'The same options are available again in 9s.', retry: false })
    expect(view(failed, null, { gpu: '0' }).start).toEqual({ disabled: false })
    const nodes = { ...failed, node: 'a', nodes: ['a', 'b'] }
    expect(view(nodes).nodes!.map(n => n.disabled)).toEqual([true, false])
    expect(view(nodes, null, { gpu: '0' })).toMatchObject({ start: null, nodes: [{ disabled: false }, { disabled: false }] })
  })
})

describe('choosing a node', () => {
  const asking = { node: 'compute2', nodes: ['compute2', 'compute3'], waking: false }

  it('offers the nodes and waits, without loading the page again', () => {
    for (const state of ['cold', 'unknown'] as const) {
      const v = view(s({ state, ...asking }))
      expect(v.title).toBe('Select a node for comfyui')
      expect(v.reloadAfterMs).toBeNull()
      expect(v.nodes).toEqual([{ name: 'compute2', last: true, disabled: false }, { name: 'compute3', last: false, disabled: false }])
    }
  })

  it('explains a failed start, and holds back only the node that is backing off', () => {
    const v = view(s({ state: 'failed', error: { kind: 'command_failed', exit_code: 1 }, retry_in_s: 9, ...asking }))
    expect(v.line).toBe('Its start command failed (exit code 1).')
    expect(v.note).toBe('Last attempt on compute2, available again in 9s. Select a node to try again.')
    expect(v.retry).toBe(false)
    expect(v.nodes!.map(n => n.disabled)).toEqual([true, false])
  })

  it('names the node while it starts', () => {
    const v = view(s({ state: 'starting', node: 'compute3' }))
    expect(v.nodes).toBeNull()
    expect(v.note).toBe('Starting on compute3')
    expect(view(pickedStatus(s({ state: 'cold', ...asking }), 'compute3')).note).toBe('Starting on compute3')
  })
})

describe('options from the choose command', () => {
  const opt = (label: string, node: string, gpu: string, same = false) => ({ label, node, arguments: { gpu }, reason: '21.4 GB free', same })
  const list = [opt('c3, GPU 1', 'c3', '1'), opt('c2, GPU 0', 'c2', '0', true)]
  const answer = { checking: false, failed: false, note: null, list }
  const plain = { node: 'c2', nodes: ['c2', 'c3'], arguments: [{ name: 'gpu', label: 'GPU', value: '0', choices: ['0', '1'] }], waking: false }

  it('offers them best first, the plain choices folded away', () => {
    const v = view(s({ ...plain, options: answer }))
    expect(v).toMatchObject({ title: 'Select an option for comfyui', line: 'Select an option to start the service', note: null, folded: true, reloadAfterMs: null })
    expect(v.options!.map(o => [o.label, o.best, o.disabled])).toEqual([['c3, GPU 1', true, false], ['c2, GPU 0', false, false]])
    expect(v.nodes).toHaveLength(2)
  })

  it('waits for the command, and falls back to the plain choices without it', () => {
    const checking = view(s({ ...plain, options: { ...answer, checking: true, list: [] } }))
    expect(checking).toMatchObject({ line: 'Checking the available options', folded: true })
    const failed = view(s({ ...plain, options: { checking: false, failed: true, note: 'No GPU answered', list: [] } }))
    expect(failed).toMatchObject({ line: 'No GPU answered', folded: false, phase: 'wait' })
    expect(view(s({ ...plain, options: { checking: false, failed: false, note: null, list: [] } })).line).toBe('No options were suggested')
  })

  it('explains a failed start and holds back only the option that is backing off', () => {
    const v = view(s({ ...plain, state: 'failed', error: { kind: 'command_failed', exit_code: 1 }, retry_in_s: 9, options: answer }))
    expect(v).toMatchObject({ phase: 'fail', line: 'Its start command failed (exit code 1).', note: 'The same option is available again in 9s.' })
    expect(v.options!.map(o => o.disabled)).toEqual([false, true])
  })

  it('holds nothing back when only the choosing failed', () => {
    const v = view(s({ ...plain, state: 'failed', error: { kind: 'choose_failed', exit_code: 1 }, retry_in_s: 9, options: answer }))
    expect(v).toMatchObject({ phase: 'fail', note: null })
    expect([...v.options!, ...v.nodes!].some(o => o.disabled)).toBe(false)
  })

  it('names what it starts with', () => {
    expect(view(s({ state: 'starting', chosen: 'c3, GPU 1', node: 'c3' })).note).toBe('Starting with c3, GPU 1')
    expect(view(pickedStatus(s({ ...plain, options: answer }), 'c3', 'c3, GPU 1'))).toMatchObject({ note: 'Starting with c3, GPU 1', options: null })
  })
})
