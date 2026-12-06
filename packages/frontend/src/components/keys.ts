import { useEffect, useRef } from 'react'
import type { Action } from '../lib/state'

const ACTION_KEYS = { s: 'start', x: 'stop', r: 'restart' } as const

/** The action a page key stands for: s start, x stop, r restart. */
export const actionForKey = (key: string): Action | undefined =>
  Object.hasOwn(ACTION_KEYS, key) ? ACTION_KEYS[key as keyof typeof ACTION_KEYS] : undefined

/** Page keys (selection, s / x / r, Esc): ignored while typing, with a modifier held, or while a dialog is
 * open (its own Enter would bubble here). `handle` returns false for keys it doesn't take; a taken key
 * hides the mouse state, so the selection brackets show again. */
export function useKeys(handle: (e: KeyboardEvent) => boolean | void) {
  const ref = useRef(handle)
  useEffect(() => {
    ref.current = handle
  })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || (e.repeat && e.key === 'Enter')) return
      if (document.querySelector('.dlg-back')) return
      if (e.target instanceof Element && e.target.closest('[role="menu"]')) return // an open menu's own keys
      // Where the key was pressed, not what has focus now: a field may have blurred itself on the way (search on Esc).
      const el = e.target instanceof Element ? e.target : document.activeElement
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) return
      if (el instanceof HTMLElement && el.isContentEditable) return
      // Enter on a focused button or link is that control's own.
      if ((e.key === 'Enter' || e.key === ' ') && el instanceof HTMLElement && el.closest('button, a')) return
      if (ref.current(e) === false) return
      e.preventDefault()
      document.body.classList.remove('mouse')
    }
    addEventListener('keydown', onKey)
    return () => removeEventListener('keydown', onKey)
  }, [])
}
