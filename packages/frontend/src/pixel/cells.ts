// The marked cells of a pixel grid, as [x, y] pairs.
export const cells = (rows: string[], mark: string) =>
  rows.flatMap((row, y) => [...row].flatMap((c, x) => (c === mark ? [[x, y] as const] : [])))

/** The wordmark's star alone (favicon, login sky). */
export const STAR = ['...x...', '...x...', '..xxx..', 'xxxxxxx', '..xxx..', '...x...', '...x...']
export const starRects = cells(STAR, 'x').map(([x, y]) => `<rect x="${x}" y="${y}" width="1" height="1"/>`).join('')
