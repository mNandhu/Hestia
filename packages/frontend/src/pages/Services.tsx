// The Services list (prototype: viewServices): status filter, then one row per service with its state and
// reason, 6-hour strip, traffic, idle countdown and controls. Keys: ↑/↓ or j/k select (pixel corner
// brackets), Enter opens, s / x / r start, stop, restart.
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { useHistories, type History } from '../api/history'
import { useNow, useServices, type LiveService } from '../api/live'
import { useConfig } from '../api/queries'
import { ACTIONS, ActionIcon, title, useControl } from '../components/control'
import { CopyServiceUrl } from '../components/CopyServiceUrl'
import { useKeys } from '../components/keys'
import { Idle, StateSprite, Strip, useServerStart } from '../components/pieces'
import { stateSince } from '../lib/changes'
import { reason, setting } from '../lib/look'
import { groups, managed, own, stateLabel, tone, type Group } from '../lib/state'
import { EmptyState } from '../pixel/Peek'
import { Loader } from '../pixel/sprites'
import { useSearch } from '../shell/search'

const FILTERS: [Group, string][] = [['all', 'All'], ['awake', 'Awake'], ['changing', 'Changing'], ['asleep', 'Asleep'], ['issues', 'Issues']]
const NO_HISTORY: History = { ops: [], capped: false, loaded: false, failed: false }

// The keyboard selection survives a trip to a service page and back.
let remembered: string | null = null

export default function Services() {
  const services = useServices()
  const [query] = useSearch()
  const [params, setParams] = useSearchParams()
  const filter = (FILTERS.find(([k]) => k === params.get('filter'))?.[0] ?? 'all') satisfies Group
  const [sel, setSel] = useState<string | null>(remembered)
  const navigate = useNavigate()
  const control = useControl()
  const now = useNow(1000)
  const since = useServerStart()
  const config = useConfig().data

  const all = services ?? []
  const q = query.trim().toLowerCase()
  const list = all.filter(groups[filter]).filter(s => s.id.toLowerCase().includes(q))
  const histories = useHistories(list.filter(managed).map(s => s.id)) // only the rows on screen
  const current = list.some(s => s.id === sel) ? sel : (list[0]?.id ?? null)
  const select = (id: string | null) => {
    remembered = id
    setSel(id)
  }

  useKeys(e => {
    const i = list.findIndex(s => s.id === current)
    const move = (d: number) => {
      const next = list[Math.max(0, Math.min(list.length - 1, i + d))]
      if (!next) return
      select(next.id)
      requestAnimationFrame(() => document.querySelector('tbody tr.sel')?.scrollIntoView({ block: 'nearest' }))
    }
    const s = list[i]
    const acts = { s: 'start', x: 'stop', r: 'restart' } as const
    if (e.key === 'ArrowDown' || e.key === 'j') move(1)
    else if (e.key === 'ArrowUp' || e.key === 'k') move(-1)
    else if (e.key === 'Enter' && s) navigate(`/services/${encodeURIComponent(s.id)}`)
    else if (e.key in acts && s) void control.run(s, acts[e.key as keyof typeof acts])
    else return false
  })

  if (!services) return <div className="panel empty"><Loader cell={5} /></div>
  if (!all.length)
    return (
      <EmptyState>
        <h2>No services yet</h2>
        <p>Add one here, or list it under <span className="mono">services:</span> in hestia.yml. Hestia picks up the file when it changes.</p>
        <Link className="btn ink notch" to="/config">Add service</Link>
      </EmptyState>
    )

  const n = (k: Group) => all.filter(groups[k]).length
  return (
    <>
      <div className="head">
        <div>
          <h1>Services</h1>
          <p className="sum">{n('awake')} awake, {n('changing')} changing, {n('asleep')} asleep{n('issues') ? `, ${n('issues')} need attention` : ''}.</p>
        </div>
        <div className="filters" role="group" aria-label="Filter">
          {FILTERS.map(([k, l]) => (
            <button
              key={k}
              className="filter"
              aria-pressed={filter === k}
              onClick={() => setParams(k === 'all' ? {} : { filter: k }, { replace: true })}
            >
              {l} <b>{n(k)}</b>
            </button>
          ))}
        </div>
      </div>
      <div className="panel">
        <table>
          <thead>
            <tr>
              <th>Service</th><th>State</th><th className="c-strip">Last 6 hours</th>
              <th className="c-traffic num">In flight</th><th className="c-traffic num">Queued</th><th className="c-idle">Idle</th>
              <th><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {list.map(s => (
              <Row
                key={s.id}
                s={s}
                selected={s.id === current}
                history={own(histories, s.id) ?? NO_HISTORY}
                now={now}
                since={since}
                startTimeout={setting(own(config?.services, s.id), 'start_timeout_s')}
                proxyPort={config?.proxy_port}
                control={control}
                open={() => {
                  select(s.id)
                  navigate(`/services/${encodeURIComponent(s.id)}`)
                }}
              />
            ))}
          </tbody>
        </table>
        {!list.length && <p className="muted" style={{ margin: 0, padding: '20px', textAlign: 'center' }}>No services match{q ? ` “${query.trim()}”` : ''}.</p>}
      </div>
    </>
  )
}

type RowProps = {
  s: LiveService
  selected: boolean
  history: History
  now: number
  since: number | null
  startTimeout: number
  proxyPort: number | undefined
  control: ReturnType<typeof useControl>
  open: () => void
}

function Row({ s, selected, history, now, since, startTimeout, proxyPort, control, open }: RowProps) {
  const upstream = s.upstream.replace(/^https?:\/\//, '')
  const stateReason = reason(s, { now, since: stateSince(s), startTimeout })
  return (
    <tr className={selected ? 'sel' : ''} onClick={open} aria-selected={selected}>
      <td>
        <div className="svc">
          <StateSprite s={s} />
          <div>
            <Link to={`/services/${encodeURIComponent(s.id)}`} onClick={e => e.stopPropagation()} style={{ textDecoration: 'none' }}>
              <b>{s.id}</b>
            </Link>
            <span>{upstream}</span>
          </div>
        </div>
      </td>
      <td>
        <span className={`state ${tone(s)}`}>{stateLabel(s)}</span>
        {stateReason && <span className="note">{stateReason}</span>}
      </td>
      <td className="c-strip">
        <Strip s={s} ops={history.ops} capped={history.capped} since={since} now={now} />
      </td>
      <td className={`c-traffic num${s.in_flight ? '' : ' zero'}`}>{s.in_flight}</td>
      <td className={`c-traffic num${s.waiting ? ' warn' : ' zero'}`}>{s.waiting}</td>
      <td className="c-idle"><Idle s={s} ops={history.ops} now={now} /></td>
      <td>
        <div className="row-actions" onClick={e => e.stopPropagation()}>
          <CopyServiceUrl id={s.id} port={proxyPort} iconOnly />
          {managed(s) &&
            ACTIONS.map(a => (
              <button
                key={a}
                {...control.button(s, a, 'icon-btn')}
                title={title(a)}
                aria-label={`${title(a)} ${s.id}`}
              >
                <ActionIcon action={a} busy={control.running(s.id, a)} />
              </button>
            ))}
        </div>
      </td>
    </tr>
  )
}
