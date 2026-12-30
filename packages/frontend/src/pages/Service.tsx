// One service (prototype: viewService): header with the big sprite, state, reason, tags and actions; the big
// 6-hour strip; the last error and problems; stats; start/stop history; settings with a health check.
// Keys: s / x / r act on it, Esc or Backspace goes back.
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useParams } from 'react-router'
import { ApiError } from '../api/client'
import { useHistory, useServerStart } from '../api/history'
import { opKey } from '../lib/history'
import { idleNow, serving, useConnection, useNow, useService, type LiveService } from '../api/liveState'
import { healthQuery, useConfig, useMetrics } from '../api/queries'
import { FailedOptions, ServiceOptions } from '../components/ServiceOptions'
import { ACTIONS, useControl } from '../components/useControl'
import { ActionIcon } from '../components/ActionIcon'
import { CopyServiceUrl } from '../components/CopyServiceUrl'
import { actionForKey, useKeys } from '../components/keys'
import { ServiceLogs } from '../components/ServiceLogs'
import { Axis, Event, Loading, StateSprite, Strip } from '../components/pieces'
import { cooldownNow, idleCommand, lastStart, reason, sleepsIn, tunnelDown } from '../lib/look'
import { can, dur, managed, own, plural, secs, stateLabel, tone } from '../lib/state'
import { EmptyState } from '../pixel/Peek'
import { Loader } from '../pixel/sprites'
import { Icon } from '../ui/icon'

export default function Service() {
  const { id = '' } = useParams()
  const s = useService(id)
  const navigate = useNavigate()
  const control = useControl()

  useKeys(e => {
    const action = actionForKey(e.key)
    if (e.key === 'Escape' || e.key === 'Backspace') navigate('/services')
    else if (action && s) void control.run(s, action)
    else return false
  })

  if (s === undefined) return <Loading />
  if (s === null)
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
  const history = useHistory(s.id)
  const since = useServerStart()
  const config = useConfig().data
  const metrics = own(useMetrics().data?.services, s.id)
  const left = sleepsIn(s, now)
  const cooldown = cooldownNow(s, now)
  const isManaged = managed(s)
  const stateReason = reason(s, { now })
  const failedOp = history.ops.find(o => o.outcome === 'error')
  const starts = metrics ? metrics.wakes.count : history.ops.filter(o => o.kind === 'start').length
  const failed = metrics ? metrics.wakes.failed : history.ops.filter(o => o.kind === 'start' && o.outcome === 'error').length
  const took = lastStart(history.ops) ?? (metrics?.wakes.ok ? metrics.wakes.last_duration_s : null)

  const idleStat =
    left != null ? dur(left)
      : serving(s, now) ? 'Busy'
        : s.state === 'ready' || s.state === null ? dur(idleNow(s, now))
          : s.state === 'unknown' ? 'Unknown' : 'Not running'

  return (
    <>
      <Link className="back" to="/services"><Icon name="back" />Services</Link>
      <section className="panel">
        <div className="dhead">
          <div><StateSprite s={s} now={now} size={42} loaderCell={12} /></div>
          <div>
            <h1>{s.id}</h1>
            <div className="meta">
              <span className={`state ${tone(s)}`}>{stateLabel(s)}</span>
              {stateReason && <span>{stateReason}</span>}
              <span className="mono">{s.upstream}</span>
              {isManaged && <>
                <span className="tag">{s.driver}</span>
                <span className="tag">ready: {s.readiness}</span>
              </>}
            </div>
          </div>
          <div className="acts">
            <CopyServiceUrl id={s.id} ownPort={s.port} port={config?.proxy_port} domain={config?.service_domain} />
            {s.automatic === null && <Choices key={s.id} s={s} {...control.choices(s)} />}
            {isManaged &&
              ACTIONS.map(a => (
                <button key={a} {...control.button(s, a, `btn notch${a === 'start' && can(s, 'start') ? ' ink' : ''}`)}>
                  <ActionIcon action={a} busy={control.busy(s, a)} />
                  {control.label(s, a)}
                </button>
              ))}
            {isManaged && (
              <button
                {...control.holdOff(s)}
                className="btn notch"
                title={s.held ? 'Allow requests to start the service again' : 'Stop the service and refuse requests until it is started or resumed'}
              >
                <Icon name="power" />{s.held ? 'Resume' : 'Keep off'}
              </button>
            )}
          </div>
        </div>
        {isManaged && <div className="dstrip">
          <div className="lbl">
            <span>Last 6 hours</span>
            <span className="legend" aria-hidden="true">
              <span><i />awake</span>
              <span><i style={{ background: 'var(--change)' }} />waking</span>
              <span><i style={{ background: 'var(--fail)' }} />failed start</span>
              <span><i style={{ background: 'var(--cell)' }} />asleep</span>
              <span><i className="nohist" />no history</span>
            </span>
          </div>
          <Strip s={s} history={history} now={now} since={since} big />
          <Axis />
        </div>}
      </section>

      {s.last_error && (
        <div className="alert" role="alert">
          <div>
            <b>{s.last_error.kind === 'process_exited' && s.state === 'cold' ? 'The process ended by itself' : `Last ${failedOp?.kind === 'stop' ? 'stop' : 'start'} failed: ${s.last_error.kind}`}{s.last_error.exit_code != null && ` (exit ${s.last_error.exit_code})`}</b>
            <p>{s.last_error.message}{s.last_error.hint && ` ${s.last_error.hint}`}</p>
            {cooldown > 0 && <p>Backing off for {dur(cooldown)}: requests get 503 until then. Starting it here skips the wait.</p>}
            {s.last_error.kind === 'choose_failed' && failedOp && <FailedOptions id={s.id} failedAt={failedOp.started_at} />}
          </div>
        </div>
      )}
      {tunnelDown(s) && (
        <div className="alert" role="alert">
          <div>
            <b>{tunnelDown(s)}</b>
            <p>Down for {dur(tunnelAge(s, now))}. Requests cannot reach the service until the tunnel reconnects; retries are automatic. The Hestia log contains the output of the command.</p>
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

      {s.automatic !== null && (
        <ServiceOptions key={s.id} s={s} {...control.choices(s)}>
          <Choices s={s} {...control.choices(s)} />
        </ServiceOptions>
      )}

      <div className="panel stats">
        <div className="stat"><div className="k">In flight</div><div className="v">{serving(s, now)}</div></div>
        <div className="stat">
          <div className="k">Queued</div>
          <div className="v" style={s.waiting ? { color: 'var(--change-t)' } : undefined}>
            {s.waiting}{s.max_waiting != null && <> <small>of {s.max_waiting}</small></>}
          </div>
        </div>
        <div className="stat"><div className="k">{left != null ? 'Sleeps in' : 'Idle'}</div><div className="v">{idleStat}</div>{idleCommand(s, now) && <div className="k">{idleCommand(s, now)}</div>}</div>
        <div className="stat"><div className="k">Last start took</div><div className="v">{isManaged ? secs(took) : '—'}</div></div>
        <div className="stat"><div className="k">Requests</div><div className="v">{metrics ? metrics.requests_total.toLocaleString('en') : '—'}</div></div>
      </div>

      <div className={isManaged ? 'cols' : 'cols single'}>
        {isManaged && <section className="panel">
          <div className="ch">
            <h2>Starts and stops</h2>
            <span>{plural(starts, 'start')}{failed ? `, ${failed} failed` : ''}</span>
          </div>
          {history.ops.length ? (
            <ul className="events">{history.ops.map(o => <Event key={opKey(o)} o={o} now={now} />)}</ul>
          ) : (
            <p style={{ margin: 0, padding: '16px 20px', color: 'var(--ink-3)' }}>No starts or stops since Hestia started.</p>
          )}
        </section>}
        <section className="panel">
          <div className="ch">
            <h2>Settings</h2>
            <Link className="btn quiet" to={`/config/${encodeURIComponent(s.id)}`} style={{ height: 28 }}>Edit</Link>
          </div>
          <dl className="kv">
            <dt>Upstream</dt><dd className="mono">{s.upstream}</dd>
            {s.tunnel && <><dt>Tunnel</dt><dd>{s.tunnel.up ? `Connected for ${dur(tunnelAge(s, now))}` : s.tunnel.last_error ? 'Down' : 'Connecting'}</dd></>}
            <dt>Health check</dt><dd className="mono">{s.health_path ? `GET ${s.health_path}` : 'TCP connect'}</dd>
            <dt>Sleep after idle</dt><dd>{s.idle_timeout_s ? dur(s.idle_timeout_s) : 'Never'}</dd>
            {s.idle_command && <><dt>Idle command</dt><dd>After {dur(s.idle_command.after_s)}</dd></>}
            <dt>Start timeout</dt><dd>{s.start_timeout_s != null ? dur(s.start_timeout_s) : 'None'}</dd>
            <dt>Queue limit</dt><dd>{s.max_waiting ?? 'None'}</dd>
          </dl>
          <HealthCheck key={s.id} id={s.id} />
        </section>
      </div>
      {s.has_logs && <ServiceLogs key={s.id} id={s.id} />}
    </>
  )
}

type ChoicesProps = { s: LiveService } & ReturnType<ReturnType<typeof useControl>['choices']>

/** The machine it runs on (D40) and the values of its commands' arguments (D41). */
function Choices({ s, disabled, choose }: ChoicesProps) {
  const hint = (locked: boolean) => (locked ? 'Changing this restarts the service' : 'Used from the next start')
  return (
    <>
      {s.nodes.length > 1 && (
        <Select label="Node" value={s.node ?? ''} values={s.nodes} disabled={disabled} title={hint(s.node_locked)} choose={node => choose({ node })} />
      )}
      {s.arguments.map(a => {
        const props = { label: a.label, value: a.value, disabled, title: hint(s.arguments_locked), choose: (value: string) => choose({ arguments: { [a.name]: value } }) }
        return a.choices.length ? <Select key={a.name} {...props} values={a.choices} /> : <Text key={a.name} {...props} />
      })}
    </>
  )
}

type ChoiceProps = { label: string; value: string; disabled: boolean; title: string; choose: (value: string) => void }

function Select({ label, value, values, disabled, title, choose }: ChoiceProps & { values: string[] }) {
  return (
    <div className="node">
      <span aria-hidden="true">{label}</span>
      <select className="notch" aria-label={label} value={value} disabled={disabled} title={title} onChange={e => choose(e.target.value)}>
        {values.map(v => <option key={v}>{v}</option>)}
      </select>
    </div>
  )
}

/** Typed freely; Enter applies it, leaving the field puts back what is in use. */
function Text({ label, value, disabled, title, choose }: ChoiceProps) {
  const [draft, setDraft] = useState<string | null>(null)
  return (
    <form className="node" onSubmit={e => {
      e.preventDefault()
      if (draft?.trim()) choose(draft.trim())
      setDraft(null)
    }}>
      <span aria-hidden="true">{label}</span>
      <input className="notch" aria-label={label} value={draft ?? value} disabled={disabled} title={`${title}. Press Enter to apply.`}
        spellCheck={false} autoComplete="off" maxLength={255}
        onChange={e => setDraft(e.target.value)} onBlur={() => setDraft(null)} />
    </form>
  )
}

const tunnelAge = (s: LiveService, now: number) => (s.tunnel?.age_s ?? 0) + Math.max(0, now - s.at) / 1000

/** One probe of the health path (or a TCP connect), when asked. */
function HealthCheck({ id }: { id: string }) {
  const live = useConnection() === 'live'
  const check = useQuery(healthQuery(id))
  const checking = check.isFetching
  const r = check.data // an older result stays beside a failed newer probe: the error is checked first
  return (
    <div className="hrow">
      <span role="status">
        {checking ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}><Loader /> Checking</span>
        ) : check.isError ? (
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
      <button className="btn notch" style={{ height: 30 }} disabled={checking || !live} onClick={() => void check.refetch()}>
        <Icon name="refresh" />Check health
      </button>
    </div>
  )
}
