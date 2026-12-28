// Types for serviceName.js (a port of the design reference, kept as plain JS so it diffs cleanly against it).
/** The filled cells of a service id in pixel letters: [x, y, letter index], `h` rows high. */
export function cells(id: string): { w: number; h: number; cells: [x: number, y: number, letter: number][] }
