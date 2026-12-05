import { Link } from 'react-router'
import { EmptyState } from '../pixel/Peek'

export default function NotFound() {
  return (
    <EmptyState>
      <h2>Nothing here</h2>
      <p>This page doesn't exist.</p>
      <Link className="btn ink notch" to="/services">Go to Services</Link>
    </EmptyState>
  )
}
