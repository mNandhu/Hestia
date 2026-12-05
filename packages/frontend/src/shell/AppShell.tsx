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

/** The signed-in app: auth gate, live stream, top bar, page, status line with Hestia. Signed out, it sends
 * you to /login?next=<this page>. */
export function AppShell() {
  const session = useSession()
  const { pathname, search } = useLocation()
  if (session.isPending) return null // the boot screen covers this
  if (session.isError) return <SetupError message={session.error.message} />
  if (!session.data) return <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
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

// 503 auth_not_configured and the like: nothing to sign in to yet.
export function SetupError({ message }: { message: string }) {
  return (
    <div className="center">
      <div className="panel empty" style={{ maxWidth: 480 }}>
        <h2>Hestia can't be managed yet</h2>
        <p>{message}</p>
        <p>Set <span className="mono">HESTIA_API_KEY</span> where Hestia runs, then reload.</p>
      </div>
    </div>
  )
}
