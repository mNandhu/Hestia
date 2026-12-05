// Confirmations: a pixel text box (double border, notched corners), the text typed out quickly (Enter
// finishes it; reduced motion shows it at once), a blinking ▼. For actions that need a choice, not for
// every click. A native modal <dialog>: focus stays inside and the page behind is inert. Esc or a click
// outside cancels (resolves null); so does leaving the page or the session. Focus returns to where it was.
import { createContext, use, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { useReducedMotion } from './motion'

export type DialogButton<T> = { label: string; value: T; primary?: boolean; quiet?: boolean }
/** `text`: plain text; `*words*` are shown bold once typed out. */
export type DialogOptions<T> = { text: string; buttons: DialogButton<T>[] }
type Ask = <T>(o: DialogOptions<T>) => Promise<T | null>

const DialogContext = createContext<Ask>(() => Promise.resolve(null))

type Open = DialogOptions<unknown> & { resolve: (v: unknown) => void }

/** Lives inside the signed-in app (AppShell): unmounting it (sign-out) cancels a pending prompt. */
export function DialogProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState<Open | null>(null)
  const current = useRef<Open | null>(null)
  const close = useCallback((v: unknown) => {
    current.current?.resolve(v)
    current.current = null
    setOpen(null)
  }, [])
  const ask = useCallback<Ask>(
    o =>
      new Promise(resolve => {
        current.current?.resolve(null) // a new prompt replaces an open one
        const next = { ...(o as DialogOptions<unknown>), resolve: resolve as (v: unknown) => void }
        current.current = next
        setOpen(next)
      }),
    [],
  )
  // Navigating away cancels; so does unmounting.
  const { pathname } = useLocation()
  useEffect(() => () => close(null), [pathname, close])
  return (
    <DialogContext value={ask}>
      {children}
      {open && <Box key={open.text} o={open} close={close} />}
    </DialogContext>
  )
}

/** `const ask = useDialog(); const choice = await ask({ text, buttons })` (null when cancelled). */
export const useDialog = () => use(DialogContext)

function Box({ o, close }: { o: Open; close: (v: unknown) => void }) {
  const plain = o.text.replace(/\*/g, '')
  const reduce = useReducedMotion()
  const [n, setN] = useState(reduce ? plain.length : 0)
  const done = n >= plain.length
  const ref = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    if (done) return
    const t = setInterval(() => setN(k => k + 2), 16)
    return () => clearInterval(t)
  }, [done])
  useEffect(() => {
    const d = ref.current
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null
    d?.showModal()
    d?.querySelector<HTMLButtonElement>('.dlg-acts button')?.focus()
    return () => {
      d?.close()
      back?.focus()
    }
  }, [])

  return (
    <dialog
      ref={ref}
      className="dlg-back"
      aria-labelledby="dlg-text"
      onCancel={e => {
        e.preventDefault()
        close(null)
      }}
      onClick={e => e.target === e.currentTarget && close(null)}
      onKeyDown={e => {
        if (e.key === 'Enter' && !done) {
          e.preventDefault()
          setN(plain.length)
        }
      }}
    >
      <div className="dlg">
        <p className="dlg-text" id="dlg-text" aria-label={plain}>
          {done ? o.text.split('*').map((part, i) => (i % 2 ? <b key={i}>{part}</b> : part)) : plain.slice(0, n)}
        </p>
        <div className="dlg-acts">
          {o.buttons.map(b => (
            <button key={b.label} className={`btn notch${b.primary ? ' ink' : b.quiet ? ' quiet' : ''}`} onClick={() => close(b.value)}>
              {b.label}
            </button>
          ))}
        </div>
        <span className="dlg-more" aria-hidden="true" />
      </div>
    </dialog>
  )
}
