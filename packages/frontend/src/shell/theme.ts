import { useSyncExternalStore } from 'react'

// The choice is system (follow the OS, the default until one is picked), day or night, remembered in this
// browser. The page itself only knows the resolved theme: `data-theme="night"` on <html>, or nothing.
export type Theme = 'day' | 'night'
export type ThemePref = 'system' | Theme
export const THEME_PREFS: readonly ThemePref[] = ['system', 'day', 'night']
const KEY = 'hestia-theme'
const dark = matchMedia('(prefers-color-scheme: dark)')
const listeners = new Set<() => void>()

function stored(): ThemePref {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'day' || v === 'night' ? v : 'system'
  } catch {
    return 'system'
  }
}

let pref = stored()
const resolve = (): Theme => (pref === 'system' ? (dark.matches ? 'night' : 'day') : pref)

function apply() {
  if (resolve() === 'night') document.documentElement.dataset.theme = 'night'
  else delete document.documentElement.dataset.theme
  listeners.forEach(f => f())
}

/** Applies the stored choice before the first render, then follows the OS while the choice is `system`. */
export function applyStoredTheme() {
  apply()
  dark.addEventListener('change', () => pref === 'system' && apply())
}

export function setThemePref(p: ThemePref) {
  pref = p
  try {
    if (p === 'system') localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, p)
  } catch { /* storage off: the choice lasts for this page */ }
  apply()
}

const subscribe = (f: () => void) => (listeners.add(f), () => void listeners.delete(f))
/** The theme on screen. */
export const useTheme = () => useSyncExternalStore(subscribe, resolve)
/** What was picked. */
export const useThemePref = () => useSyncExternalStore(subscribe, () => pref)
