import { Link } from 'react-router'
import { useServices } from '../api/liveState'
import { stateLabel, tone } from '../lib/state'

/** The status bar under the top bar: one block per service in its state colour (changing ones blink,
 * unknown is a checkerboard); grows on hover to show the names; each block links to its service. Keyed by
 * id, so blocks update in place and keyboard focus survives. */
export function FleetBar() {
  const services = useServices() ?? []
  return (
    <nav className="pulse" aria-label="All services by state">
      {services.map(s => (
        <Link key={s.id} className={`pb t-${tone(s)}`} to={`/services/${encodeURIComponent(s.id)}`} title={`${s.id}: ${stateLabel(s)}`}>
          <span>{s.id}</span>
        </Link>
      ))}
    </nav>
  )
}
