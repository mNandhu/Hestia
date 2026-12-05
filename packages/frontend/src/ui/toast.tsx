import { createContext, use, useCallback, useRef, useState, type ReactNode } from 'react'

type Toast = (message: string) => void
const ToastContext = createContext<Toast>(() => {})

/** One toast at a time, bottom centre, ~2.4 s. The only element with a shadow. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [msg, setMsg] = useState<{ text: string; show: boolean }>({ text: '', show: false })
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const toast = useCallback<Toast>(text => {
    setMsg({ text, show: true })
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setMsg(m => ({ ...m, show: false })), 2400)
  }, [])
  return (
    <ToastContext value={toast}>
      {children}
      <div className={`toast${msg.show ? ' show' : ''}`} role="status">{msg.text}</div>
    </ToastContext>
  )
}

export const useToast = () => use(ToastContext)
