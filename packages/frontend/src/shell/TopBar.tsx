import { useEffect, useRef } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { useConnection } from '../api/live'
import { useLogout } from '../api/session'
import { Wordmark } from '../pixel/Wordmark'
import { Loader, Sprite } from '../pixel/sprites'
import { Icon } from '../ui/icon'
import { useToast } from '../ui/toast'
import { FleetBar } from './FleetBar'
import { useSearch } from './search'
import { setTheme, useTheme } from './theme'

export function TopBar() {
  const conn = useConnection()
  const [query, setQuery] = useSearch()
  const theme = useTheme()
  const logout = useLogout()
  const toast = useToast()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const search = useRef<HTMLInputElement>(null)

  // `/` focuses the search box (not while typing elsewhere).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = document.activeElement
      if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) return
      if (document.querySelector('.dlg-back')) return
      e.preventDefault()
      search.current?.focus()
    }
    addEventListener('keydown', onKey)
    return () => removeEventListener('keydown', onKey)
  }, [])

  return (
    <header className="top">
      <div className="top-in">
        <Link to="/services" aria-label="Hestia home" className="wordmark"><Wordmark height={22} /></Link>
        <nav className="tabs" aria-label="Main">
          <NavLink to="/services">Services</NavLink>
          <NavLink to="/activity">Activity</NavLink>
          <NavLink to="/config">Config</NavLink>
        </nav>
        <div className="right">
          <span className="live" role="status">
            {conn === 'live' ? (
              <><Sprite name="dot" size={14} /><span>Live</span></>
            ) : (
              <><Loader color="var(--change)" /><span style={{ color: 'var(--change-t)' }}>{conn === 'connecting' ? 'Connecting' : 'Reconnecting'}</span></>
            )}
          </span>
          <label className="search">
            <Icon name="search" />
            <input
              ref={search}
              value={query}
              onChange={e => {
                setQuery(e.target.value)
                if (pathname !== '/services') navigate('/services')
              }}
              onKeyDown={e => {
                if (e.key !== 'Escape') return
                e.preventDefault() // Esc clears the search; it doesn't also go back a page
                setQuery('')
                e.currentTarget.blur()
              }}
              placeholder="Search services"
              aria-label="Search services"
            />
            <kbd>/</kbd>
          </label>
          <button className="icon-btn" title="Switch day / night" onClick={() => setTheme(theme === 'night' ? 'day' : 'night')}>
            <Icon name="half" />
          </button>
          <button className="icon-btn" title="Sign out" onClick={() => logout.mutate(undefined, { onError: e => toast(`Couldn't sign out: ${e.message}`) })} disabled={logout.isPending}>
            <Icon name="out" />
          </button>
        </div>
      </div>
      <FleetBar />
    </header>
  )
}
