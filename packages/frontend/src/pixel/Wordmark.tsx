import { useMemo } from 'react'
import { wordmark, type WordmarkOptions } from './wordmark'

type Props = {
  /** Cap height in px: 22 in the top bar, 56 on the boot screen, 64 (52 narrow) on login. */
  height: number
  /** Letters drop in one by one, the star pops last (boot screen). */
  animate?: boolean
  className?: string
} & Pick<WordmarkOptions, 'starStyle'>

/** The pixel wordmark with its star. Gets the dithered shadow from 40 px up (it turns to mush below). */
export function Wordmark({ height, animate, className = '', starStyle }: Props) {
  const html = useMemo(() => wordmark(height, { star: true, shadow: height >= 40 ? 'dither' : null, starStyle }), [height, starStyle])
  return (
    <span
      className={`wordmark${animate ? ' wm-anim' : ''} ${className}`}
      role="img"
      aria-label="Hestia"
      // Our own generated SVG, no outside input.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}
