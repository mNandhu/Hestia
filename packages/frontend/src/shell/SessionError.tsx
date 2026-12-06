import { Loader } from '../pixel/sprites'
import { failureText } from './gate'

/** The very first session read failed (no network, a 500): we don't know whether you're signed in. */
export function SessionError({ error, retrying, onRetry }: { error: Error; retrying: boolean; onRetry: () => void }) {
  return (
    <div className="center">
      <div className="panel empty" style={{ maxWidth: 480 }} role="alert">
        <h2>Couldn't check your session</h2>
        <p>{failureText(error)}</p>
        <button className="btn notch" disabled={retrying} onClick={onRetry}>
          {retrying ? <><Loader cell={3} /> Checking</> : 'Try again'}
        </button>
      </div>
    </div>
  )
}
