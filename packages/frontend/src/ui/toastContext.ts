import { createContext, use } from 'react'

export type Toast = (message: string) => void
export const ToastContext = createContext<Toast>(() => {})

export const useToast = () => use(ToastContext)
