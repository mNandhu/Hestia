export type WordmarkOptions = {
  /** A one-pixel drop shadow: dithered at 40 px and up, never at header size. */
  shadow?: 'dither' | 'solid' | null
  /** The i's dot as a four-point sparkle (class `wg`), which twinkles. */
  star?: boolean
  /** Inline style for the star, e.g. hide it while it's being conjured. */
  starStyle?: string
  nodot?: boolean
  bow?: boolean
  fade?: boolean
}
/** Svg string of the wordmark, `height` px for the letters' cap height. */
export function wordmark(height: number, o?: WordmarkOptions): string
