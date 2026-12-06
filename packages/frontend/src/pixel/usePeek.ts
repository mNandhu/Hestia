// Hestia's peek hooks (the layers are drawn imperatively by hestia.js; see Peek.tsx).
import { createContext, use, useEffect, useState, type RefObject } from 'react'
import { useReducedMotion } from '../ui/motion'
import { peek, stop, type Mood } from './hestia'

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
export const HerContext = createContext<{ elsewhere: boolean; claim: () => () => void }>({ elsewhere: false, claim: () => () => {} })

/** True while another component (an empty state) is showing her. */
export const useHerElsewhere = () => use(HerContext).elsewhere
