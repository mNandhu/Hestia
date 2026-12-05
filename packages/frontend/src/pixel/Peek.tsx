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

// Hover is worked out from the pointer position over her head and shoulders: her layers stay
// click-through, so she never takes clicks from the page, and swapping frames can't strand the bubble.
// The last pointer position is kept across hides, so the answer is re-checked whenever she comes back.
const pointer: { x: number | null; y: number } = { x: null, y: 0 }

export function useHestiaHover(el: RefObject<HTMLElement | null>, enabled: boolean) {
  const [over, setOver] = useState(false)
  useEffect(() => {
    if (!enabled) return
    const check = () => {
      const r = el.current?.getBoundingClientRect()
      const { x, y } = pointer
      setOver(!!r && r.width > 0 && x != null && x >= r.left + 2 && x <= r.right - 2 && y >= r.top + 20 && y <= r.bottom - 6)
    }
    const move = (e: PointerEvent) => {
      pointer.x = e.pointerType === 'mouse' ? e.clientX : null
      pointer.y = e.clientY
      check()
    }
    const leave = () => {
      pointer.x = null
      check()
    }
    const frame = requestAnimationFrame(check) // she just (re)appeared: where is the pointer now?
    addEventListener('pointermove', move, { passive: true })
    addEventListener('resize', check)
    document.documentElement.addEventListener('pointerleave', leave)
    return () => {
      cancelAnimationFrame(frame)
      removeEventListener('pointermove', move)
      removeEventListener('resize', check)
      document.documentElement.removeEventListener('pointerleave', leave)
    }
  }, [el, enabled])
  return enabled && over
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

export function SpeechBubble({ children, className }: { children: ReactNode; className: string }) {
  return (
    <div className={`bubble ${className}`} role="status">
      <p>{children}</p>
      <svg width="12" height="12" viewBox="0 0 6 6" shapeRendering="crispEdges" aria-hidden="true">
        <path fill="var(--surface)" d="M1 0h4v1H4v1H3v1H2v1H1z" />
        <path fill="var(--ink)" d="M0 0h1v5H0zM1 5h1v1H1zM5 0h1v1H5zM4 1h1v1H4zM3 2h1v1H3zM2 3h1v1H2zM1 4h1v1H1z" />
      </svg>
    </div>
  )
}

/** An empty panel with Hestia peeking over its top edge, looking around. `children` go in the panel
 * (`.empty`: a heading, a line, maybe a button). */
export function EmptyState({ children, speech }: { children: ReactNode; speech?: string }) {
  const back = useRef<HTMLDivElement>(null), front = useRef<HTMLDivElement>(null)
  const { claim } = use(HerContext)
  useEffect(claim, [claim])
  usePeek(back, front, 'curious', 2)
  const over = useHestiaHover(back, Boolean(speech))
  const top = peekTop(2)
  return (
    <div className={`empty-wrap${speech ? ' with-bubble' : ''}`}>
      {over && <SpeechBubble className="empty-bubble">{speech}</SpeechBubble>}
      <div className="pk" ref={back} style={{ top }} aria-hidden="true" />
      <div className="panel empty">{children}</div>
      <div className="pk front" ref={front} style={{ top }} aria-hidden="true" />
    </div>
  )
}
