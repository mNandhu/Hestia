// Hestia peeking over an edge: head and shoulders behind it, gloved hands curled over it in front. Two
// empty layers she's drawn into (imperatively, by hestia.js); React never renders children into them.
import { createContext, use, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useReducedMotion } from '../ui/motion'
import { peek, peekTop, stop, type Mood } from './hestia'

/** Plays `mood` into the two layers (null: nothing). Restarts on a reduced-motion change. */
export function usePeek(back: RefObject<HTMLElement | null>, front: RefObject<HTMLElement | null>, mood: Mood | null, scale = 2) {
  const reduce = useReducedMotion()
  useEffect(() => {
    const b = back.current, f = front.current
    if (!mood || !b || !f) return
    peek(b, f, mood, scale)
    return () => stop([b, f])
  }, [back, front, mood, scale, reduce])
}

// Only one Hestia on screen at a time: while an empty state shows her, the status-line one hides.
const HerContext = createContext<{ elsewhere: boolean; claim: () => () => void }>({ elsewhere: false, claim: () => () => {} })

export function HerProvider({ children }: { children: ReactNode }) {
  const [n, setN] = useState(0)
  const [claim] = useState(() => () => {
    setN(k => k + 1)
    return () => setN(k => k - 1)
  })
  return <HerContext value={{ elsewhere: n > 0, claim }}>{children}</HerContext>
}

/** True while another component (an empty state) is showing her. */
export const useHerElsewhere = () => use(HerContext).elsewhere

/** An empty panel with Hestia peeking over its top edge, looking around. `children` go in the panel
 * (`.empty`: a heading, a line, maybe a button). */
export function EmptyState({ children }: { children: ReactNode }) {
  const back = useRef<HTMLDivElement>(null), front = useRef<HTMLDivElement>(null)
  const { claim } = use(HerContext)
  useEffect(claim, [claim])
  usePeek(back, front, 'curious', 2)
  const top = peekTop(2)
  return (
    <div className="empty-wrap">
      <div className="pk" ref={back} style={{ top }} aria-hidden="true" />
      <div className="panel empty">{children}</div>
      <div className="pk front" ref={front} style={{ top }} aria-hidden="true" />
    </div>
  )
}
