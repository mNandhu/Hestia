// One service (prototype: viewService): header with the big sprite, state, reason, tags and actions; the big
// 6-hour strip; the last error and problems; stats; start/stop history; settings with a health check.
// Keys: s / x / r act on it, Esc or Backspace goes back.
import { useMutation } from '@tanstack/react-query'
import { Link, useNavigate, useParams } from 'react-router'
import { ApiError, api, unwrap, type Schemas } from '../api/client'
import { useHistory } from '../api/history'
import { idleNow, useConnection, useNow, useServices, type LiveService } from '../api/live'
import { useConfig, useMetrics } from '../api/queries'
import { ACTIONS, ActionIcon, title, useControl } from '../components/control'
import { useKeys } from '../components/keys'
import { Axis, Event, StateSprite, Strip, useServerStart } from '../components/pieces'
import { stateSince } from '../lib/changes'
import { cooldownNow, lastStart, reason, setting, sleepsIn } from '../lib/look'
import { can, dur, managed, own, plural, secs, stateLabel, tone } from '../lib/state'
import { EmptyState } from '../pixel/Peek'
import { Loader } from '../pixel/sprites'
import { Icon } from '../ui/icon'

export default function Service() {
  const { id = '' } = useParams()
  const services = useServices()
  const s = services?.find(x => x.id === id)
  const navigate = useNavigate()
  const control = useControl()

  useKeys(e => {
    const acts = { s: 'start', x: 'stop', r: 'restart' } as const
    if (e.key === 'Escape' || e.key === 'Backspace') navigate('/services')
    else if (e.key in acts && s) void control.run(s, acts[e.key as keyof typeof acts])
    else return false
  })

  if (!services) return <div className="panel empty"><Loader cell={5} /></div>
  if (!s)
    return (
      <EmptyState>
        <h2>No service called “{id}”</h2>
        <p>It isn't in hestia.yml, or it was removed.</p>
        <Link className="btn ink notch" to="/services">Back to Services</Link>
      </EmptyState>
    )
  return <Detail s={s} control={control} />
}

function Detail({ s, control }: { s: LiveService; control: ReturnType<typeof useControl> }) {
  const now = useNow(1000)
  const since = useServerStart()
  const history = useHistory(s.id)
  const raw = own(useConfig().data?.services, s.id)
  const metrics = own(useMetrics().data?.services, s.id)
  const startTimeout = setting(raw, 'start_timeout_s')
  const maxWaiting = setting(raw, 'max_waiting')
  const left = sleepsIn(s, now)
  const cooldown = cooldownNow(s, now)
  const isManaged = managed(s)
  const failedOp = history.ops.find(o => o.outcome === 'error')
  const starts = metrics ? metrics.wakes.count : history.ops.filter(o => o.kind === 'start').length
  const failed = metrics ? metrics.wakes.failed : history.ops.filter(o => o.kind === 'start' && o.outcome === 'error').length
  const took = lastStart(history.ops) ?? (metrics?.wakes.ok ? metrics.wakes.last_duration_s : null)

  const idleStat =
    left != null ? dur(left)
      : s.in_flight ? 'Busy'
        : s.state === 'ready' || s.state === null ? dur(idleNow(s, now))
          : s.state === 'unknown' ? 'Unknown' : 'Not running'

  return (
    <>
      <Link className="back" to="/services"><Icon name="back" />Services</Link>
      <section className="panel">
        <div className="dhead">
          <div><StateSprite s={s} size={42} loaderCell={12} /></div>
          <div>
            <h1>{s.id}</h1>
            <div className="meta">
              <span className={`state ${tone(s)}`}>{stateLabel(s)}</span>
              <span>{reason(s, { now, since: stateSince(s), startTimeout })}</span>
              <span className="mono">{s.upstream}</span>
              <span className="tag">{s.driver}</span>
              {isManaged && <span className="tag">ready: {s.readiness}</span>}
            </div>
          </div>
          <div className="acts">
            {isManaged ? (
              ACTIONS.map(a => (
                <button key={a} {...control.button(s, a, `btn notch${a === 'start' && can(s, 'start') ? ' ink' : ''}`)}>
                  <ActionIcon action={a} busy={control.running(s.id, a)} />
                  {title(a)}
                </button>
              ))
            ) : (
              <span className="tag">proxy only</span>
            )}
          </div>
        </div>
        <div className="dstrip">
          <div className="lbl">
            <span>Last 6 hours</span>
            {!isManaged ? <span>Not managed: Hestia only forwards requests to it, so it has no wake or sleep history.</span> : <span className="legend" aria-hidden="true">
              <span><i />awake</span>
              <span><i style={{ background: 'var(--change)' }} />waking</span>
              <span><i style={{ background: 'var(--fail)' }} />failed start</span>
              <span><i style={{ background: 'var(--cell)' }} />asleep</span>
              <span><i className="nohist" />no history</span>
            </span>}
          </div>
          <Strip s={s} ops={history.ops} capped={history.capped} since={since} now={now} big />
          <Axis />
        </div>
      </section>

      {s.last_error && (
        <div className="alert" role="alert">
          <div>
            <b>Last {failedOp?.kind === 'stop' ? 'stop' : 'start'} failed: {s.last_error.kind}{s.last_error.exit_code != null && ` (exit ${s.last_error.exit_code})`}</b>
            <p>{s.last_error.message}{s.last_error.hint && ` ${s.last_error.hint}`}</p>
            {cooldown > 0 && <p>Backing off for {dur(cooldown)}: requests get 503 until then. Starting it here skips the wait.</p>}
          </div>
        </div>
      )}
      {s.problems.map((p, i) => (
        <div className="alert grey" key={i}>
          <div>
            <b>{p.purpose === 'status' ? "Can't read the state" : `The ${p.purpose} command can't run`}</b>
            <p>{p.message}{p.hint && ` ${p.hint}`}</p>
          </div>
        </div>
      ))}

      <div className="panel stats">
        <div className="stat"><div className="k">In flight</div><div className="v">{s.in_flight}</div></div>
        <div className="stat">
          <div className="k">Queued</div>
          <div className="v" style={s.waiting ? { color: 'var(--change-t)' } : undefined}>{s.waiting} <small>of {maxWaiting}</small></div>
        </div>
        <div className="stat"><div className="k">{left != null ? 'Sleeps in' : 'Idle'}</div><div className="v">{idleStat}</div></div>
        <div className="stat"><div className="k">Last start took</div><div className="v">{isManaged ? secs(took) : '—'}</div></div>
        <div className="stat"><div className="k">Requests</div><div className="v">{metrics ? metrics.requests_total.toLocaleString('en') : '—'}</div></div>
      </div>

      <div className="cols">
        <section className="panel">
          <div className="ch">
            <h2>Starts and stops</h2>
            {isManaged && <span>{plural(starts, 'start')}{failed ? `, ${failed} failed` : ''}</span>}
          </div>
          {!isManaged ? (
            <p style={{ margin: 0, padding: '16px 20px', color: 'var(--ink-3)' }}>Hestia only proxies this service.</p>
          ) : history.ops.length ? (
            <ul className="events">{history.ops.map(o => <Event key={`${o.kind}:${o.started_at}`} o={o} now={now} />)}</ul>
          ) : (
            <p style={{ margin: 0, padding: '16px 20px', color: 'var(--ink-3)' }}>No starts or stops since Hestia started.</p>
          )}
        </section>
        <section className="panel">
          <div className="ch">
            <h2>Settings</h2>
            <Link className="btn quiet" to={`/config/${encodeURIComponent(s.id)}`} style={{ height: 28 }}>Edit</Link>
          </div>
          <dl className="kv">
            <dt>Upstream</dt><dd className="mono">{s.upstream}</dd>
            <dt>Health check</dt><dd className="mono">{s.health_path ? `GET ${s.health_path}` : 'TCP connect'}</dd>
            <dt>Sleep after idle</dt><dd>{s.idle_timeout_s ? dur(s.idle_timeout_s) : 'Never'}</dd>
            <dt>Start timeout</dt><dd>{isManaged ? dur(startTimeout) : 'None'}</dd>
            <dt>Queue limit</dt><dd>{maxWaiting}</dd>
          </dl>
          <HealthCheck key={s.id} id={s.id} />
        </section>
      </div>
    </>
  )
}

type Health = Schemas['HealthView']

/** `GET .../health`: one probe of the health path (or a TCP connect), on demand. */
function HealthCheck({ id }: { id: string }) {
  const live = useConnection() === 'live'
  const check = useMutation<Health, Error>({
    mutationFn: () => unwrap(api.GET('/api/v1/services/{service_id}/health', { params: { path: { service_id: id } } })),
  })
  const r = check.data
  return (
    <div className="hrow">
      <span role="status">
        {check.isPending ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}><Loader /> Checking</span>
        ) : check.error ? (
          <span style={{ color: 'var(--fail-t)', fontWeight: 600 }}>{check.error instanceof ApiError ? `${check.error.kind}: ${check.error.message}` : check.error.message}</span>
        ) : r ? (
          <>
            <span style={{ color: r.ok ? 'var(--awake-t)' : 'var(--fail-t)', fontWeight: 600 }}>
              {r.ok ? (r.status_code != null ? `${r.status_code} OK` : 'Reachable') : (r.error ?? (r.status_code != null ? `HTTP ${r.status_code}` : 'Not reachable'))}
            </span>{' '}
            in {Math.round(r.latency_ms)} ms
          </>
        ) : (
          'Not checked yet'
        )}
      </span>
      <button className="btn notch" style={{ height: 30 }} disabled={check.isPending || !live} onClick={() => check.mutate()}>
        <Icon name="refresh" />Check health
      </button>
    </div>
  )
}
