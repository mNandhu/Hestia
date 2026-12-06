import { useEffect } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router'
import { LiveProvider } from '../api/live'
import { useSession } from '../api/session'
import { HerProvider } from '../pixel/Peek'
import { SearchProvider } from './search'
import { StatusLine } from './StatusLine'
import { TopBar } from './TopBar'
import { useTheme } from './theme'
import { useTabStatus } from './useTabStatus'
import { Loader } from '../pixel/sprites'
import { DialogProvider } from '../ui/dialog'
import { SessionError } from './SessionError'
import { SetupError } from './SetupError'
import { gate } from './gate'

/** The signed-in app: auth gate, live stream, top bar, page, status line with Hestia. Signed out, it sends
 * you to /login?next=<this page>. */
export function AppShell() {
  const session = useSession()
  const { pathname, search } = useLocation()
  const g = gate(session)
  if (g.show === 'wait') return null // the boot screen covers this
  if (g.show === 'setup') return <SetupError message={g.error.message} />
  if (g.show === 'failed') return <SessionError error={g.error} retrying={session.isFetching} onRetry={() => void session.refetch()} />
  if (g.show === 'login') return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
  return (
    <LiveProvider>
      <SearchProvider>
        <HerProvider>
          <DialogProvider>
            <Chrome />
          </DialogProvider>
        </HerProvider>
      </SearchProvider>
    </LiveProvider>
  )
}

function Chrome() {
  const theme = useTheme()
  useTabStatus(theme)
  const { pathname } = useLocation()
  useEffect(() => {
    scrollTo(0, 0) // returns a Promise in newer browsers: don't return it from the effect
  }, [pathname])
  // Moving the mouse or touching hides the keyboard selection brackets; a key brings them back (pages remove
  // it). A touch screen starts without them: there may be no keyboard at all.
  useEffect(() => {
    const move = () => document.body.classList.add('mouse')
    if (matchMedia('(hover: none)').matches) move()
    addEventListener('mousemove', move, { passive: true })
    addEventListener('touchstart', move, { passive: true })
    return () => {
      removeEventListener('mousemove', move)
      removeEventListener('touchstart', move)
    }
  }, [])
  return (
    <div id="app">
      <TopBar />
      <div className="stale-note" role="status">
        <Loader />
        Connection lost. Showing the last known state while Hestia reconnects.
      </div>
      <main>
        <Outlet />
      </main>
      <StatusLine />
    </div>
  )
}
