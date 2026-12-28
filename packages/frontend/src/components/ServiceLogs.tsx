// The service's own log (D39): what its `logs` command prints, read only while the panel is open. It refreshes
// while the end is in view; scrolling up holds the text still.
import { useQuery } from '@tanstack/react-query'
import { useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api/client'
import { useConnection } from '../api/liveState'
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
          onScroll={({ currentTarget: e }) => setAtEnd(e.scrollHeight - e.scrollTop - e.clientHeight < 24)}>{output}</pre>
      ) : r ? (
        !failure && <p className="logs-note">The log command returned no output.</p>
      ) : !failure && (
        <p className="logs-note" role="status">{live ? <><Loader /> Loading</> : 'Not connected'}</p>
      )}
      {r && (
        <div className="hrow">
          <span>{!live ? 'Not connected' : atEnd ? `Refreshes every ${LOGS_REFRESH_S} seconds` : 'Paused while scrolled up'}</span>
          {!atEnd && <button className="btn notch" style={{ height: 30 }} onClick={() => setAtEnd(true)}>Go to latest</button>}
        </div>
      )}
    </>
  )
}
