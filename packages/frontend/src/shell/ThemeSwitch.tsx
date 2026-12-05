import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Icon, type IconName } from '../ui/icon'
import { THEME_PREFS, setThemePref, useTheme, useThemePref, type ThemePref } from './theme'

const LABEL = { system: 'System', day: 'Day', night: 'Night' } as const
const ICON: Record<ThemePref, IconName> = { system: 'half', day: 'sun', night: 'moon' }

/** System / Day / Night as icon buttons in the status filter's segmented style (login page). */
export function ThemeSwitch({ className = '' }: { className?: string }) {
  const pref = useThemePref()
  return (
    <div className={`filters ${className}`} role="group" aria-label="Theme">
      {THEME_PREFS.map(p => (
        <button key={p} type="button" className="filter" aria-pressed={pref === p} aria-label={LABEL[p]} title={LABEL[p]} onClick={() => setThemePref(p)}>
          <Icon name={ICON[p]} />
        </button>
      ))}
    </div>
  )
}

/** The top bar's theme button: its icon is the choice, and it opens a System / Day / Night menu. Arrows move,
 * Enter or Space picks, Esc or a click elsewhere closes. */
export function ThemeMenu() {
  const pref = useThemePref()
  const theme = useTheme()
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (!open) return
    box.current?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus()
    const away = (e: PointerEvent) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false)
    }
    addEventListener('pointerdown', away)
    return () => removeEventListener('pointerdown', away)
  }, [open])

  const close = () => {
    setOpen(false)
    button.current?.focus()
  }
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const items = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? [])]
    const at = items.indexOf(document.activeElement as HTMLElement)
    const go = (i: number) => items[(i + items.length) % items.length]?.focus()
    if (e.key === 'Escape') close()
    else if (e.key === 'ArrowDown') go(at + 1)
    else if (e.key === 'ArrowUp') go(at - 1)
    else if (e.key === 'Home') go(0)
    else if (e.key === 'End') go(-1)
    else if (e.key === 'Tab') return setOpen(false)
    else return
    e.preventDefault()
  }

  return (
    <div className="theme-menu" ref={box} onKeyDown={open ? onKey : undefined}>
      <button
        ref={button}
        className="icon-btn"
        title={`Theme: ${pref === 'system' ? `system (${theme})` : pref}`}
        aria-label="Theme"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(o => !o)}
      >
        <Icon name={ICON[pref]} />
      </button>
      {open && (
        <div className="menu panel" role="menu" aria-label="Theme">
          {THEME_PREFS.map(p => (
            <button
              key={p}
              type="button"
              role="menuitemradio"
              aria-checked={pref === p}
              tabIndex={-1}
              onClick={() => {
                setThemePref(p)
                close()
              }}
            >
              <Icon name={ICON[p]} />
              {LABEL[p]}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
