import { useRef } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { useLogout } from '../api/session'
import { useKeys } from '../components/keys'
import { Wordmark } from '../pixel/Wordmark'
import { Icon } from '../ui/icon'
import { useToast } from '../ui/toastContext'
import { FleetBar } from './FleetBar'
import { useSearch } from './searchContext'
import { ThemeMenu } from './ThemeSwitch'

export function TopBar() {
  const [query, setQuery] = useSearch()
  const logout = useLogout()
  const toast = useToast()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const search = useRef<HTMLInputElement>(null)

  // `/` focuses the search box (`useKeys` skips typing, modifiers and open dialogs).
  useKeys(e => {
    if (e.key !== '/') return false
    search.current?.focus()
  })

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
          <ThemeMenu />
          <button className="icon-btn" title="Sign out" onClick={() => logout.mutate(undefined, { onError: e => toast(`Couldn't sign out: ${e.message}`) })} disabled={logout.isPending}>
            <Icon name="out" />
          </button>
        </div>
      </div>
      <FleetBar />
    </header>
  )
}
