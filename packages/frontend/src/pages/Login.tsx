import { useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { Navigate, useSearchParams } from 'react-router'
import { ApiError } from '../api/client'
import { useLogin, useSession } from '../api/session'
import { safeNext } from '../lib/next'
import { conjure, stop } from '../pixel/hestia'
import { Loader } from '../pixel/sprites'
import { starRects } from '../pixel/cells'
import { Wordmark } from '../pixel/Wordmark'
import { useBooted } from '../shell/bootContext'
import { gate } from '../shell/gate'
import { SessionError } from '../shell/SessionError'
import { SetupError } from '../shell/SetupError'
import { ThemeSwitch } from '../shell/ThemeSwitch'
import { useReducedMotion } from '../ui/motion'

// Faint pixel stars behind the page: [left %, top %, scale].
const SKY: [number, number, number][] = [[8, 14, 3], [21, 30, 2], [33, 9, 2], [47, 22, 3], [62, 12, 2], [74, 34, 2], [86, 18, 3], [93, 41, 2], [14, 48, 2], [55, 44, 2], [79, 8, 2]]

function Sky() {
  return (
    <div className="login-sky" aria-hidden="true">
      {SKY.map(([x, y, s]) => (
        <svg
          key={`${x},${y}`}
          viewBox="0 0 7 7"
          width={7 * s}
          height={7 * s}
          style={{ left: `${x}%`, top: `${y}%` }}
          fill="var(--ink-3)"
          shapeRendering="crispEdges"
          // The star's own rects (pixel/sprites), no outside input.
          dangerouslySetInnerHTML={{ __html: starRects }}
        />
      ))}
    </div>
  )
}

// The mark steps down to 52 px under 420 px wide.
const narrow = matchMedia('(max-width: 419.98px)')
const subscribeNarrow = (f: () => void) => {
  narrow.addEventListener('change', f)
  return () => narrow.removeEventListener('change', f)
}
const useWordmarkHeight = () => (useSyncExternalStore(subscribeNarrow, () => narrow.matches) ? 52 : 64)

/** Hestia conjures the wordmark's star each time the page is entered: after the boot screen (so it's seen) and
 * once the fonts are in (so the layout she measures has settled). A resize re-measures and just idles. */
function useConjure(box: React.RefObject<HTMLDivElement | null>, her: React.RefObject<HTMLDivElement | null>, fx: React.RefObject<HTMLDivElement | null>) {
  const booted = useBooted()
  const reduced = useReducedMotion() // replay under the new setting when it changes
  useEffect(() => {
    if (!booted) return
    let visit = 0 // a cast that finishes measuring after the page was left (or recast) is stale
    let started = false // until the intro plays, a resize has nothing to redo: the intro measures last
    const herEl = her.current
    const cast = (settled: boolean) => {
      const v = ++visit
      void document.fonts.ready.then(() => {
        const b = box.current, h = her.current, f = fx.current
        const wm = b?.querySelector<HTMLElement>('.wordmark'), card = b?.querySelector<HTMLElement>('form')
        if (v !== visit || !b || !h || !f || !wm || !card) return
        started = true
        conjure({ box: b, wm, card, her: h, fx: f }, { settled })
      })
    }
    cast(false)
    let t: ReturnType<typeof setTimeout>
    const resize = () => {
      clearTimeout(t)
      t = setTimeout(() => started && cast(true), 150)
    }
    addEventListener('resize', resize)
    return () => {
      visit = -1 // leaving mid-cast: nothing stale gets applied
      clearTimeout(t)
      removeEventListener('resize', resize)
      if (herEl) stop([herEl])
    }
  }, [booted, reduced, box, her, fx])
}

/** A countdown in whole seconds: `start(n)` begins it, and it ticks down to 0. Monotonic clock, so a
 * system clock change doesn't stretch or cut the wait. */
function useCountdown() {
  const [clock, setClock] = useState<{ until: number; now: number } | null>(null)
  const until = clock && clock.now < clock.until ? clock.until : null // null once it has run out
  useEffect(() => {
    if (until === null) return
    const t = setInterval(() => setClock({ until, now: performance.now() }), 250)
    return () => clearInterval(t)
  }, [until])
  const left = clock ? Math.max(0, Math.ceil((clock.until - clock.now) / 1000)) : 0
  const start = (seconds: number | null) => {
    const now = performance.now()
    setClock(seconds ? { until: now + seconds * 1000, now } : null)
  }
  return [left, start] as const
}

export default function Login() {
  const session = useSession()
  const login = useLogin()
  const [params] = useSearchParams()
  const box = useRef<HTMLDivElement>(null)
  const her = useRef<HTMLDivElement>(null)
  const fx = useRef<HTMLDivElement>(null)
  // The key lives only in the input: read on submit, cleared after a successful sign-in.
  const input = useRef<HTMLInputElement>(null)
  const [countdown, startCountdown] = useCountdown()
  const [fail, setFail] = useState<ApiError | null>(null)
  const height = useWordmarkHeight()
  useConjure(box, her, fx)

  if (session.data) return <Navigate to={safeNext(params.get('next'))} replace />

  // No API key configured where Hestia runs: say so up front, not after a key is pasted.
  const g = gate(session)
  if (g.show === 'setup') return <SetupError message={g.error.message} />
  // The session is unknown (no network, a 500): a valid cookie may exist, so don't offer the key form yet.
  if (g.show === 'failed') return <SessionError error={g.error} retrying={session.isFetching} onRetry={() => void session.refetch()} />

  // The failure is kept here (useLogin holds neither the key nor the error).
  const limited = fail?.status === 429 || fail?.kind === 'rate_limited'
  const locked = limited && countdown > 0
  // `said` goes to the live region once; the ticking seconds are shown beside it, hidden from screen readers.
  let said = '', shown = ''
  if (fail) {
    if (fail.status === 401) said = shown = "That key isn't right."
    else if (limited) {
      if (fail.retryAfter !== null) said = `Too many attempts. Sign in unlocks in ${fail.retryAfter} seconds.`
      else said = shown = 'Too many attempts. Try again shortly.'
      if (countdown > 0) shown = `Too many attempts. Try again in ${countdown}s.`
    } else said = shown = fail.message
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    const el = input.current
    if (!el || !el.value || locked || login.isPending) return
    startCountdown(null)
    setFail(null)
    login.mutate(el.value, {
      onAccepted: () => {
        el.value = ''
      },
      onError: e => {
        const f = e instanceof ApiError ? e : new ApiError(0, 'network', e instanceof TypeError ? "Couldn't reach Hestia." : e.message, {}, null)
        setFail(f)
        startCountdown(f.retryAfter)
        el.focus() // the button was disabled under the user's focus
      },
    })
  }

  return (
    <div className="center">
      <Sky />
      <ThemeSwitch className="login-theme" />
      <div className="login" ref={box}>
        <Wordmark height={height} />
        <div className="cj-her" ref={her} aria-hidden="true" />
        <form className="panel" onSubmit={submit} noValidate autoComplete="off">
          <p>Paste the management API key. Hestia trades it for a session cookie and doesn't keep the key in the browser.</p>
          <div className="field">
            <label htmlFor="key">API key</label>
            <input id="key" ref={input} type="password" className="mono" autoComplete="off" spellCheck={false} />
          </div>
          <p className="msg" role="alert">
            <span className="sr-only">{said}</span>
            <span aria-hidden="true">{shown}</span>
          </p>
          <button className="btn ink notch" disabled={login.isPending || locked}>
            {login.isPending ? <><Loader cell={3} /> Signing in</> : 'Sign in'}
          </button>
        </form>
        <div className="cj-fx" ref={fx} aria-hidden="true" />
      </div>
    </div>
  )
}
