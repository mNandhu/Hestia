// What a service with a `choose` command starts with (D43): the command decides at each start, or the owner pinned
// a node and arguments. The command runs only when the panel is opened, or asked again.
import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { ApiError } from '../api/client'
import { useConnection, useNow, type LiveService } from '../api/liveState'
import { lastOptionsQuery, optionsQuery } from '../api/queries'
import { dur } from '../lib/state'
import { Loader } from '../pixel/sprites'
import { Icon } from '../ui/icon'
import { changeText, same, type Change } from './useControl'

type Props = { s: LiveService; disabled: boolean; choose: (change: Change) => void }

/** "compute3, GPU 1": what it uses now, or did last. */
const inUse = (s: LiveService) => changeText(s, { node: s.node ?? undefined, arguments: Object.fromEntries(s.arguments.map(a => [a.name, a.value])) })

function summary(s: LiveService): string {
  if (!s.automatic) return `Pinned: ${inUse(s)}`
  const why = s.choice_reason ? `. ${s.choice_reason}` : ''
  return s.node_locked || s.arguments_locked ? `Automatic: ${inUse(s)}${why}` : `Automatic. Last: ${inUse(s)}${why}`
}

/** `children`: the plain controls, for combinations the command doesn't offer. */
export function ServiceOptions({ s, disabled, choose, children }: Props & { children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <section className="panel opts" aria-labelledby="options-title">
      <div className="ch" style={open ? undefined : { borderBottom: 0 }}>
        <h2 id="options-title">Start options</h2>
        <p>{summary(s)}</p>
        <button className="btn quiet" style={{ height: 28 }} aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? 'Hide options' : 'Show options'}
        </button>
      </div>
      {open && <Offered s={s} disabled={disabled} choose={choose}>{children}</Offered>}
    </section>
  )
}

function Offered({ s, disabled, choose, children }: Props & { children: ReactNode }) {
  const live = useConnection() === 'live'
  const now = useNow(1000)
  const look = useQuery({ ...optionsQuery(s.id), enabled: live })
  const r = look.data
  const failure = look.isError
    ? (look.error instanceof ApiError ? `${look.error.kind}: ${look.error.message}` : look.error.message)
    : r?.error && `${r.error.message}${r.error.exit_code != null ? ` (exit ${r.error.exit_code})` : ''}${r.error.hint ? `: ${r.error.hint}` : ''}`
  const locked = s.node_locked || s.arguments_locked

  return (
    <>
      <ul>
        <li>
          <div><b>Automatic</b><span className="why">The best option is used at each start</span></div>
          <button className="btn notch" disabled={disabled || !!s.automatic} onClick={() => choose({ automatic: true })}>{s.automatic ? 'Selected' : 'Select'}</button>
        </li>
        {!look.isError && r?.options.map((o, i) => {
          const change: Change = { node: o.node ?? undefined, arguments: Object.keys(o.arguments).length ? o.arguments : undefined }
          const pinned = !s.automatic && same(s, change)
          return (
            <li key={o.label}>
              <div><b>{o.label}</b>{i === 0 && <span className="tag">Best match</span>}{o.reason && <div className="why">{o.reason}</div>}</div>
              <button className="btn notch" aria-label={`Pin ${o.label}`} disabled={disabled || pinned} onClick={() => choose(change)}
                title={locked ? 'Used for every start. A different option restarts the service' : 'Used for every start from now on'}>{pinned ? 'Pinned' : 'Pin'}</button>
            </li>
          )
        })}
      </ul>
      {!r && !failure && <p className="logs-note" role="status">{live ? <><Loader /> Checking the available options</> : 'Not connected'}</p>}
      {failure && <p className="logs-note bad" role="alert">{failure}</p>}
      {!failure && r && (r.note || !r.options.length) && <p className="logs-note">{r.note ?? 'No options were suggested. The last choice is used.'}</p>}
      {!look.isError && r?.output && <pre className="opts-out" tabIndex={0} aria-label="Output of the selection command">{r.output}</pre>}
      <div className="hrow">
        <div className="opts-more"><span>Other options</span>{children}</div>
        <div className="opts-more">
          {r && <span>Checked {dur(r.age_s + Math.max(0, now - look.dataUpdatedAt) / 1000)} ago</span>}
          <button className="btn notch" style={{ height: 30 }} disabled={!live || look.isFetching} onClick={() => void look.refetch()}>
            <Icon name="refresh" />Check again
          </button>
        </div>
      </div>
    </>
  )
}

/** What the command printed when it failed the last start. */
export function FailedOptions({ id, failedAt }: { id: string; failedAt: number }) {
  const live = useConnection() === 'live'
  const output = useQuery({ ...lastOptionsQuery(id, failedAt), enabled: live }).data?.output
  return output ? <pre className="opts-out" tabIndex={0} aria-label="Output of the selection command">{output}</pre> : null
}
