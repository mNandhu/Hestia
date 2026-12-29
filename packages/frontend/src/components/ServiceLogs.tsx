// The service's own log (D39): what its `logs` command prints, read only while the panel is open. It refreshes
// while the end is in view; scrolling up holds the text still.
import { useQuery } from '@tanstack/react-query'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { useConnection, useNow } from '../api/liveState'
import { LOGS_REFRESH_S, logsQuery } from '../api/queries'
import { Loader } from '../pixel/sprites'

export function ServiceLogs({ id }: { id: string }) {
  const [open, setOpen] = useState(false)
  return (
    <section className="panel logs" aria-labelledby="logs-title">
      <div className="ch">
        <h2 id="logs-title">Logs</h2>
        <button className="btn quiet" style={{ height: 28 }} aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? 'Hide logs' : 'Show logs'}
        </button>
      </div>
      {open && <LogOutput id={id} />}
    </section>
  )
}

function LogOutput({ id }: { id: string }) {
  const live = useConnection() === 'live'
  const [atEnd, setAtEnd] = useState(true)
  const box = useRef<HTMLPreElement>(null)
  const logs = useQuery({ ...logsQuery(id), enabled: live, refetchInterval: live && atEnd ? LOGS_REFRESH_S * 1000 : false })
  const r = logs.data
  const output = r?.output

  // Coming back to the end reads at once, so the countdown starts from a fresh read.
  const follow = (end: boolean) => {
    if (end && !atEnd && live) void logs.refetch()
    setAtEnd(end)
  }

  useLayoutEffect(() => {
    if (atEnd && box.current) box.current.scrollTop = box.current.scrollHeight
  }, [output, atEnd])

  const failure = logs.isError
    ? (logs.error instanceof ApiError ? `${logs.error.kind}: ${logs.error.message}` : logs.error.message)
    : r?.error && `${r.error.message}${r.error.exit_code != null ? ` (exit ${r.error.exit_code})` : ''}${r.error.hint ? `: ${r.error.hint}` : ''}`

  return (
    <>
      {failure && <p className="logs-note bad" role="alert">{failure}</p>}
      {r?.truncated && <p className="logs-note">Earlier output is omitted.</p>}
      {output ? (
        <pre ref={box} tabIndex={0} aria-label={`Log of ${id}`}
          onScroll={({ currentTarget: e }) => follow(e.scrollHeight - e.scrollTop - e.clientHeight < 24)}>{output}</pre>
      ) : r ? (
        !failure && <p className="logs-note">The log command returned no output.</p>
      ) : !failure && (
        <p className="logs-note" role="status">{live ? <><Loader /> Loading</> : 'Not connected'}</p>
      )}
      {r && (
        <div className="hrow">
          {!live ? <span>Not connected</span> : !atEnd ? <span>Paused while scrolled up</span>
            : <Countdown since={Math.max(logs.dataUpdatedAt, logs.errorUpdatedAt)} reading={logs.isFetching} />}
          {!atEnd && <button className="btn notch" style={{ height: 30 }} onClick={() => follow(true)}>Go to latest</button>}
        </div>
      )}
    </>
  )
}

// A read is often over in a blink: its animation is shown for at least this long.
const READ_SHOWN_MS = 900

/** Seconds until the next read, which is due `LOGS_REFRESH_S` after the last one ended: a cell per second, spent
 *  cells giving off an ember, all refilled by the read. */
function Countdown({ since, reading }: { since: number; reading: boolean }) {
  const now = useNow(250)
  const [shown, setShown] = useState(reading)
  const from = useRef(0)
  if (reading && !shown) setShown(true)

  useEffect(() => {
    if (reading) {
      from.current = performance.now()
      return
    }
    const t = setTimeout(() => setShown(false), Math.max(0, from.current + READ_SHOWN_MS - performance.now()))
    return () => clearTimeout(t)
  }, [reading])

  const left = Math.min(LOGS_REFRESH_S, Math.max(1, Math.ceil(LOGS_REFRESH_S - (now - since) / 1000)))

  return (
    <span className="next-read">
      <span className={`fuse${shown ? ' fill' : ''}`} aria-hidden="true">
        {Array.from({ length: LOGS_REFRESH_S }, (_, i) => <i key={i} className={!shown && i >= left ? 'out' : undefined} />)}
      </span>
      {shown ? 'Refreshing' : `Refreshes in ${left} s`}
    </span>
  )
}
