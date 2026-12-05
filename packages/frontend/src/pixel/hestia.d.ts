// Types for hestia.js (a port of the design reference, kept as plain JS so it diffs cleanly against it).

export type Mood = 'quiet' | 'busy' | 'dozing' | 'alarmed' | 'curious'
export type Frame = { ms: number; html?: string[]; run?: () => void }
/** Layer elements she plays into. The player keeps its timer on the first one. */
export type Layers = HTMLElement[]

export const W: number
export const H: number
export const PAD: number
export const EDGE: number
export const CUT: number
export const PAL: Record<string, string>
export const SEQ: Record<Mood, { loop: boolean; note: string; frames: unknown[] }>

/** Svg string of a character grid at integer `scale`, auto-outlined. */
export function draw(rows: string[], scale: number, y0?: number, y1?: number): string
/** Plays frames into the layers; looping, or once then `then`. Stops when the layers leave the page. */
export function play(els: Layers, frames: Frame[], loop: boolean, then?: () => void): void
export function stop(els: Layers): void
/** A status-line / empty-state peek into two layers: `back` behind the edge, `front` (hands) above it. */
export function peek(back: HTMLElement, front: HTMLElement, name: Mood, scale?: number): void
/** Where to put the peek layers: px above the edge she peeks over (negative). */
export function peekTop(scale: number): number
export function peekFrames(name: Mood, scale: number): Frame[]
/** The login lockup: she conjures the wordmark's star. Call once laid out; `settled` skips to the idle. */
export function conjure(
  els: { box: HTMLElement; wm: HTMLElement; card: HTMLElement; her: HTMLElement; fx: HTMLElement },
  opts?: { scale?: number; inset?: number; settled?: boolean },
): void
