import { cells } from '../pixel/serviceName'

/** How the name sits on the page: letter pixels `z` grid pixels big, in lines that fit `gridW` (long ids wrap). */
export function layoutName(id: string, gridW: number) {
  const room = gridW - 8
  const whole = cells(id)
  if (whole.w * 2 <= room) return { z: 2, lines: [whole] }
  const lines: string[] = []
  let line = ''
  // by the id's own parts, and inside a part only when it can't fit a line by itself
  for (const part of id.match(/[^-]*-|[^-]+/g) ?? []) {
    if (line && cells(line + part).w > room) { lines.push(line); line = '' }
    for (const ch of part) {
      if (line && cells(line + ch).w > room) { lines.push(line); line = '' }
      line += ch
    }
  }
  if (line) lines.push(line)
  return { z: 1, lines: lines.map(cells) }
}
