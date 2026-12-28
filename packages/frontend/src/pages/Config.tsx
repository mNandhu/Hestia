import { useEffect, useReducer, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useBeforeUnload, useBlocker, useNavigate, useParams } from 'react-router'
import { api, unwrap, type Schemas } from '../api/client'
import { useConfigRevision, useConnection, useServices } from '../api/liveState'
import { keys } from '../api/query'
import { configSnapshot, useConfig, type ConfigSnapshot } from '../api/queries'
import { ConfigFields } from '../components/ConfigFields'
import { canRemove as removable, canRoute as routable, canSave as savable, draftReducer, emptyDraft, noIssues, prepareWrite, reject, view, withoutFieldIssue, withoutIssues, type Write } from '../components/configDraft'
import { configId, serializeDefinition, type Field, type Issues } from '../components/configModel'
import { plural, spriteFor, tone } from '../lib/state'
import { Loader, Sprite } from '../pixel/sprites'
import { useDialog } from '../ui/dialogContext'
import { Icon } from '../ui/icon'
import { useToast } from '../ui/toastContext'
import './config.css'

const servicePath = '/api/v1/config/services/{service_id}'

export default function Config() {
  const { id } = useParams()
  const query = useConfig()
  const [issues, setIssues] = useState<Record<string, Issues>>({})

  if (!query.data) return (
    <div className="panel empty">
      {query.isError
        ? <><h2>Couldn’t load hestia.yml</h2><p role="alert">{query.error.message}</p>
            <button className="btn notch" onClick={() => void query.refetch()} disabled={query.isFetching}>Reload</button></>
        : <><Loader /><p role="status">Loading config…</p></>}
    </div>
  )

  return <Editor key={id ?? '/config'} selected={id} config={query.data} query={query} issues={issues} setIssues={setIssues} />
}

function Editor({ selected, config, query, issues, setIssues }: {
  selected: string | undefined
  config: ConfigSnapshot
  query: ReturnType<typeof useConfig>
  issues: Record<string, Issues>
  setIssues: (update: (current: Record<string, Issues>) => Record<string, Issues>) => void
}) {
  const navigate = useNavigate()
  const ask = useDialog()
  const toast = useToast()
  const client = useQueryClient()
  const services = useServices()
  const live = useConnection() === 'live'
  const liveRevision = useConfigRevision()
  const [state, dispatch] = useReducer(draftReducer, emptyDraft)
  const [reloading, setReloading] = useState(false)
  const form = useRef<HTMLFormElement>(null)
  const focusWanted = useRef(false)
  const [, setFocusAsked] = useState(0)
  const navigatingAfterWrite = useRef(false)
  const { refetch } = query

  const mutation = useMutation({
    mutationFn: async ({ id, revision, body }: Write) => {
      if (!live) throw new Error('Wait for Hestia to reconnect and try again.')
      const params = { path: { service_id: id }, header: { 'if-match': `"${revision}"` } }
      const raw = body
        ? await unwrap(api.PUT(servicePath, { params, body, bodySerializer: serializeDefinition, parseAs: 'text' }))
        : await unwrap(api.DELETE(servicePath, { params, parseAs: 'text' }))
      // A write answers with the config plus `synced` (ConfigWriteView).
      return configSnapshot(raw) as ConfigSnapshot & Pick<Schemas['ConfigWriteView'], 'synced'>
    },
  })

  const context = { config, selected }
  const current = view(state, context, liveRevision)
  const { base, id, edits, definition, dirty, missing, needsReload } = current
  const { localErrors, message } = state
  const canRoute = routable(config)
  const pending = reloading || mutation.isPending
  // The status line shows the running revision; the form's own is shown only when it differs.
  const running = liveRevision ?? base.running_revision
  const currentIssues = Object.hasOwn(issues, id) ? issues[id] : noIssues
  const busy = { live, pending, readFailed: query.isError }
  const canSave = savable(current, context, busy)
  const canRemove = removable(current, context, busy)

  // Only API writes emit config.changed. Check for hand edits while a draft is open.
  useEffect(() => {
    if (!dirty || !live || pending) return
    const timer = setInterval(() => { void refetch({ cancelRefetch: false }) }, 5000)
    return () => clearInterval(timer)
  }, [dirty, live, pending, refetch])

  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    !navigatingAfterWrite.current && (dirty || pending) && currentLocation.pathname !== nextLocation.pathname,
  )
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (pending) {
      blocker.reset()
      return
    }
    void ask({
      text: 'Discard your changes to hestia.yml?',
      buttons: [{ label: 'Keep editing', value: false }, { label: 'Discard changes', value: true, primary: true }],
    }).then(discard => {
      if (discard) {
        // Their field errors described the edits just thrown away.
        setIssues(previous => withoutIssues(previous, id))
        blocker.proceed()
      } else blocker.reset()
    })
  }, [ask, blocker, pending, id, setIssues])

  useBeforeUnload(event => {
    if (dirty || pending) event.preventDefault()
  })

  function change(field: Field, value: string) {
    focusWanted.current = false
    dispatch({ type: 'edit', ...context, field, value })
    setIssues(previous => withoutFieldIssue(previous, id, field.key))
  }

  function changeId(value: string) {
    dispatch({ type: 'editId', ...context, value })
    setIssues(previous => withoutFieldIssue(previous, id, 'id'))
  }

  async function discard() {
    if (!await ask({
      text: 'Discard your changes? The form goes back to what is in hestia.yml.',
      buttons: [{ label: 'Discard changes', value: true, primary: true }, { label: 'Keep editing', value: false }],
    })) return
    dispatch({ type: 'discard' })
    setIssues(previous => withoutIssues(previous, id))
    toast('Changes discarded')
  }

  async function reload() {
    setReloading(true)
    const result = await refetch()
    setReloading(false)
    if (!result.isSuccess) return
    dispatch({ type: 'reload', snapshot: result.data })
  }

  // Focus the first bad field once it's there to take it: the errors, the unfolded section and the end of the
  // write (which disables every field) can each arrive in a render of their own.
  const focusError = () => {
    focusWanted.current = true
    setFocusAsked(n => n + 1) // the errors may be the same as last time: render anyway
  }
  useEffect(() => {
    if (!focusWanted.current || pending) return
    const field = form.current?.querySelector<HTMLElement>('[aria-invalid="true"]:enabled')
    if (!field) return
    focusWanted.current = false
    const folded = field.closest('details')
    if (folded) folded.open = true // the user may have closed it over an error
    field.focus()
  })

  function rejected(error: unknown) {
    const rejection = reject(error, id)
    dispatch({ type: 'rejected', rejection })
    if (rejection.issues) {
      const { issues: incoming } = rejection
      setIssues(() => incoming)
    }
    if (rejection.focus) focusError()
  }

  async function write(write: Write, destination?: string) {
    dispatch({ type: 'write' })
    try {
      const saved = await mutation.mutateAsync(write)
      await client.cancelQueries({ queryKey: keys.config })
      client.setQueryData(keys.config, saved)
      void client.invalidateQueries({ queryKey: keys.config })
      dispatch({ type: 'saved' })
      setIssues(() => ({}))
      toast(saved.synced === false
        ? 'Applied, but hestia.yml may not survive a crash (directory sync failed)'
        : write.body ? 'Saved' : 'Service removed')
      if (destination) {
        navigatingAfterWrite.current = true
        try {
          await navigate(destination, { replace: true })
        } finally {
          navigatingAfterWrite.current = false
        }
      }
    } catch (error) {
      rejected(error)
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    const prepared = prepareWrite(current, context)
    if ('errors' in prepared) {
      dispatch({ type: 'localErrors', errors: prepared.errors })
      focusError()
      return
    }
    dispatch({ type: 'localErrors', errors: {} })
    await write(prepared.write, selected ? undefined : configId(id))
  }

  async function remove() {
    if (!selected || !canRemove) return
    if (!await ask({
      text: `Remove *${selected}* from hestia.yml? ${definition.driver === 'process' ? 'Its process ends once in-flight requests have finished.' : 'A running service will keep running and in-flight requests can finish.'}${dirty ? ' Your unsaved edits will be discarded.' : ''}`,
      buttons: [{ label: 'Cancel', value: false }, { label: 'Remove service', value: true, primary: true }],
    })) return
    await write({ id: selected, revision: base.revision }, '/config')
  }

  return (
    <>
      {(needsReload || query.isError) && (
        <div className="banner" role="status">
          <p>{query.isError ? query.error.message : <><b>hestia.yml changed on disk.</b> Reload to get the new version. Your edits stay in the form.</>}</p>
          <button className="btn notch" disabled={pending || !live} onClick={() => void reload()}>{reloading ? 'Reloading…' : 'Reload'}</button>
        </div>
      )}
      <div className="config">
        <nav className="panel pick" aria-label="Services in hestia.yml">
          {Object.keys(config.services).map(sid => {
            const service = services?.find(s => s.id === sid)
            const changing = service && tone(service) === 'change'
            const issue = Object.hasOwn(issues, sid) ? issues[sid] : noIssues
            const count = Object.keys(sid === selected ? { ...issue.fields, ...localErrors } : issue.fields).length + issue.service.length
            return (
              <Link key={sid} to={configId(sid)} aria-current={selected === sid ? 'true' : undefined} className="config-pick">
                {changing ? <Loader cell={2} reverse={service.state === 'stopping'} /> : <Sprite name={service ? spriteFor(service) : 'q'} />}
                <span className="config-pick-id">{sid}</span>
                {count > 0 && <span className="err">{plural(count, 'error')}</span>}
              </Link>
            )
          })}
          <Link to="/config" aria-current={selected === undefined ? 'true' : undefined} className="config-pick"><Icon name="plus" /> Add service</Link>
        </nav>
        <form className="panel config-form" noValidate ref={form} onSubmit={event => void save(event)}>
          <header className="sec config-head">
            <h2>{selected ?? 'Add service'}</h2>
            <div className="config-actions">
              {selected && canRoute && !missing && <button type="button" className="btn quiet" disabled={!canRemove} onClick={() => void remove()}><Icon name="trash" /> Remove service</button>}
              <button type="button" className="btn quiet" disabled={!dirty || pending} onClick={() => void discard()}>Discard</button>
              <button type="submit" className="btn ink notch" disabled={!canSave}>{mutation.isPending ? 'Saving…' : 'Save changes'}</button>
            </div>
            {running && running !== base.revision && (
              <span className="rev" title="The status line shows the running revision">
                Form revision <span className="mono">{base.revision.slice(0, 8)}</span>, running <span className="mono">{running.slice(0, 8)}</span>
              </span>
            )}
          </header>
          {(missing || message || currentIssues.service.length > 0) && (
            <div className="sec config-errors" role="alert">
              {missing && <p>There's no service called {selected} in hestia.yml. Select a service or choose Add service.</p>}
              {message && <p>{message}</p>}
              {currentIssues.service.map((issue, index) => <p key={index}>{issue}</p>)}
            </div>
          )}
          {(!missing || dirty) && (
            <ConfigFields config={config} base={definition} edits={edits} id={id} setId={selected === undefined ? changeId : undefined}
              errors={{ ...currentIssues.fields, ...localErrors }} disabled={pending || missing || (!selected && !canRoute)} change={change} />
          )}
        </form>
      </div>
    </>
  )
}
