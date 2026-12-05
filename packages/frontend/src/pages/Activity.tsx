// Activity (prototype: viewActivity): one 6-hour lane per managed service on a shared time axis, so you can
// see what was awake at the same time; below it, every start and stop across services, newest first.
import { useMemo } from 'react'
import { useHistories } from '../api/history'
import { useNow, useServices } from '../api/live'
import { Axis, Event, StateSprite, Strip, useServerStart } from '../components/pieces'
import { managed, own } from '../lib/state'
import { EmptyState } from '../pixel/Peek'
import { Loader } from '../pixel/sprites'

export default function Activity() {
  const services = useServices()
  const list = (services ?? []).filter(managed)
  const histories = useHistories(list.map(s => s.id))
  const now = useNow(1000)
  const since = useServerStart()
  const all = Object.values(histories)
  // Re-sorted only when a history changes, not on every tick.
  const ops = useMemo(() => Object.values(histories).flatMap(h => h.ops).sort((a, b) => b.started_at - a.started_at), [histories])

  if (!services) return <div className="panel empty"><Loader cell={5} /></div>
  const loading = all.some(h => !h.loaded)
  if (!ops.length && loading) return <div className="panel empty"><Loader cell={5} /></div>
  if (!ops.length && all.some(h => h.failed))
    return (
      <div className="panel empty">
        <h2>Couldn't load the history</h2>
        <p>Hestia didn't answer. Reload the page to try again.</p>
      </div>
    )
  if (!ops.length)
    return (
      <EmptyState speech="All quiet so far.">
        <h2>Nothing has woken up yet</h2>
        <p>Starts and stops show up here as they happen. Hestia keeps the last 50 per service until it restarts.</p>
      </EmptyState>
    )

  return (
    <>
      <div className="head">
        <div>
          <h1>Activity</h1>
          <p className="sum">When each service was awake over the last 6 hours, and every start and stop.</p>
        </div>
      </div>
      <section className="panel lanes">
        {list.map(s => {
          const h = own(histories, s.id)
          return (
            <div className="lane" key={s.id}>
              <StateSprite s={s} size={14} loaderCell={3} />
              <b>{s.id}</b>
              <Strip s={s} ops={h?.ops ?? []} capped={h?.capped ?? false} since={since} now={now} />
            </div>
          )
        })}
        <Axis />
      </section>
      <section className="panel" style={{ marginTop: 12 }}>
        <div className="ch"><h2>Starts and stops</h2><span>{ops.length} event{ops.length === 1 ? '' : 's'}</span></div>
        <ul className="events">
          {ops.map(o => <Event key={`${o.service_id}:${o.kind}:${o.started_at}`} o={o} who={o.service_id} now={now} />)}
        </ul>
      </section>
    </>
  )
}
