import { createContext, use, useEffect, useState, type ReactNode } from 'react'
import { useSession } from '../api/session'
import { Wordmark } from '../pixel/Wordmark'
import { Loader } from '../pixel/sprites'

const BootContext = createContext(false)

/** True once the boot screen has gone: one-shot animations (her jolt, the login cast) wait for it. */
export const useBooted = () => use(BootContext)

/** The boot screen: letters drop in, the star pops, the loader runs, until the session is known (and at
 * least long enough for the drop-in to be seen). */
export function Boot({ children }: { children: ReactNode }) {
  const session = useSession()
  const [minDone, setMinDone] = useState(false)
  useEffect(() => {
    const t = setTimeout(() => setMinDone(true), 900)
    return () => clearTimeout(t)
  }, [])
  const booted = minDone && !session.isPending
  return (
    <BootContext value={booted}>
      {children}
      <div className={`boot${booted ? ' done' : ''}`} aria-hidden="true">
        <div>
          <Wordmark height={56} animate />
          <Loader cell={5} />
        </div>
      </div>
    </BootContext>
  )
}
