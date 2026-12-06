// 503 auth_not_configured: nothing to sign in to yet.
export function SetupError({ message }: { message: string }) {
  return (
    <div className="center">
      <div className="panel empty" style={{ maxWidth: 480 }}>
        <h2>Hestia can't be managed yet</h2>
        <p>{message}</p>
        <p>Set <span className="mono">HESTIA_API_KEY</span> where Hestia runs, then reload.</p>
      </div>
    </div>
  )
}
