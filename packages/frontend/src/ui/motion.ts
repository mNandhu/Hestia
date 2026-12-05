import { useSyncExternalStore } from 'react'

const mq = matchMedia('(prefers-reduced-motion: reduce)')
const subscribe = (f: () => void) => {
  mq.addEventListener('change', f)
  return () => mq.removeEventListener('change', f)
}
/** prefers-reduced-motion, live: pixel animations restart under the new setting when it changes. */
export const useReducedMotion = () => useSyncExternalStore(subscribe, () => mq.matches)
