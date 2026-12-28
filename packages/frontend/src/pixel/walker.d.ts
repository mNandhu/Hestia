// Types for walker.js (a port of the design reference, kept as plain JS so it diffs cleanly against it).
export type View = 'front' | 'q3' | 'side' | 'back'
export type Face = 'open' | 'blink' | 'smile' | 'up' | 'strain' | 'shock' | 'worry'
type Point = [x: number, y: number]
export const W: number
export const H: number
/** y of the soles, and the rows of headroom above her. */
export const FOOT: number
export const OY: number
export function build(
  view: View,
  opts?: { step?: number | null; face?: Face; head?: View | null; dir?: 1 | -1; reach?: { near?: Point; far?: Point } | null; hair?: number; dip?: number; lean?: number },
): string[]
