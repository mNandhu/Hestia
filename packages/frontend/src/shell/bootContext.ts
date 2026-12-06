import { createContext, use } from 'react'

export const BootContext = createContext(false)

/** True once the boot screen has gone: one-shot animations (her jolt, the login cast) wait for it. */
export const useBooted = () => use(BootContext)
