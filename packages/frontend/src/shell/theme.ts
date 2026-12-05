import { useSyncExternalStore } from 'react'

// Day is the default; night is a toggle (not the OS setting), remembered in this browser.
export type Theme = 'day' | 'night'
const KEY = 'hestia-theme'
const listeners = new Set<() => void>()

export function applyStoredTheme() {
  if (localStorage.getItem(KEY) === 'night') document.documentElement.dataset.theme = 'night'
}
const current = (): Theme => (document.documentElement.dataset.theme === 'night' ? 'night' : 'day')

export function setTheme(t: Theme) {
  if (t === 'night') document.documentElement.dataset.theme = 'night'
  else delete document.documentElement.dataset.theme
  localStorage.setItem(KEY, t)
  listeners.forEach(f => f())
}

export const useTheme = () =>
  useSyncExternalStore(f => (listeners.add(f), () => void listeners.delete(f)), current)
