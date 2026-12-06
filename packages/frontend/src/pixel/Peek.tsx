// Hestia peeking over an edge: head and shoulders behind it, gloved hands curled over it in front. Two
// empty layers she's drawn into (imperatively, by hestia.js); React never renders children into them.
import { use, useEffect, useRef, useState, type ReactNode } from 'react'
import { peekTop } from './hestia'
import { HerContext, useHestiaHover, usePeek } from './usePeek'

export function HerProvider({ children }: { children: ReactNode }) {
  const [n, setN] = useState(0)
  const [claim] = useState(() => () => {
    setN(k => k + 1)
    return () => setN(k => k - 1)
  })
  return <HerContext value={{ elsewhere: n > 0, claim }}>{children}</HerContext>
}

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
