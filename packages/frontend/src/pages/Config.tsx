import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useBeforeUnload, useBlocker, useNavigate, useParams } from 'react-router'
import { ApiError, api, unwrap } from '../api/client'
import { useConfigRevision, useConnection, useServices } from '../api/live'
import { keys } from '../api/query'
import { configSnapshot, useConfig, type ConfigSnapshot } from '../api/queries'
import { ConfigFields } from '../components/ConfigFields'
import { buildDefinition, configId, definitionForWrite, dropDriverEdits, fieldTier, fieldValue, serializeDefinition, serviceIssues, tierAllowed, type ConfigView, type Field, type Issues, type Values } from '../components/configModel'
import { plural, spriteFor, tone } from '../lib/state'
import { Loader, Sprite } from '../pixel/sprites'
import { useDialog } from '../ui/dialog'
import { Icon } from '../ui/icon'
import { useToast } from '../ui/toast'
import './config.css'

const servicePath = '/api/v1/config/services/{service_id}'
const noIssues: Issues = { fields: {}, service: [] }

type Draft = { base: ConfigSnapshot; id: string; edits: Values }
type Write = { id: string; revision: string; body?: ConfigView['services'][string] }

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
  const [draft, setDraft] = useState<Draft | null>(null)
  const [localErrors, setLocalErrors] = useState<Values>({})
  const [stale, setStale] = useState(false)
  const [reloading, setReloading] = useState(false)
  const [message, setMessage] = useState('')
  const form = useRef<HTMLFormElement>(null)
  const navigatingAfterWrite = useRef(false)
  const { refetch } = query

  const mutation = useMutation({
    mutationFn: async ({ id, revision, body }: Write) => {
      if (!live) throw new Error('Wait for Hestia to reconnect and try again.')
      const params = { path: { service_id: id }, header: { 'if-match': `"${revision}"` } }
      const raw = body
        ? await unwrap(api.PUT(servicePath, { params, body, bodySerializer: serializeDefinition, parseAs: 'text' }))
        : await unwrap(api.DELETE(servicePath, { params, parseAs: 'text', headers: { 'Content-Type': 'application/json' } }))
      return configSnapshot(raw)
    },
  })

  const base = draft?.base ?? config
  const id = selected ?? draft?.id ?? ''
  const edits = draft?.edits ?? {}
  const dirty = Boolean(draft && (draft.id !== (selected ?? '') || Object.keys(edits).length))
  const definition = selected && Object.hasOwn(base.services, selected) ? base.services[selected] : {}
  const missing = selected !== undefined && !Object.hasOwn(config.services, selected)
  const canRoute = tierAllowed('routing', config.edit_level)
  const pending = reloading || mutation.isPending
  const staleDraft = dirty && (
    base.revision !== config.revision || Boolean(liveRevision && liveRevision !== base.revision && liveRevision !== base.running_revision)
  )
  const needsReload = stale || staleDraft
  // The status line shows the running revision; the form's own is shown only when it differs.
  const running = liveRevision ?? base.running_revision
  const currentIssues = Object.hasOwn(issues, id) ? issues[id] : noIssues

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
        setIssues(previous => {
          if (!Object.hasOwn(previous, id)) return previous
          const next = { ...previous }
          delete next[id]
          return next
        })
        blocker.proceed()
      } else blocker.reset()
    })
  }, [ask, blocker, pending, id, setIssues])

  useBeforeUnload(event => {
    if (dirty || pending) event.preventDefault()
  })

  function clearErrors(key: string) {
    setMessage('')
    setLocalErrors(previous => {
      const next = { ...previous }
      delete next[key]
      return next
    })
    setIssues(previous => {
      if (!Object.hasOwn(previous, id) || !Object.hasOwn(previous[id].fields, key)) return previous
      const fields = { ...previous[id].fields }
      delete fields[key]
      return { ...previous, [id]: { ...previous[id], fields } }
    })
  }

  function change(field: Field, value: string) {
    const next = { ...edits }
    if (value === fieldValue(definition, field)) delete next[field.key]
    else next[field.key] = value

    if (field.key === 'driver' && value === 'none' && !Object.hasOwn(next, 'driver')) dropDriverEdits(next)
    setDraft(Object.keys(next).length || id !== (selected ?? '') ? { base, id, edits: next } : null)
    clearErrors(field.key)
  }

  function changeId(value: string) {
    setDraft(value || Object.keys(edits).length ? { base, id: value, edits } : null)
    clearErrors('id')
  }

  async function discard() {
    if (!await ask({
      text: 'Discard your changes? The form goes back to what is in hestia.yml.',
      buttons: [{ label: 'Discard changes', value: true, primary: true }, { label: 'Keep editing', value: false }],
    })) return
    setDraft(null)
    setLocalErrors({})
    setMessage('')
    setIssues(previous => {
      const next = { ...previous }
      delete next[id]
      return next
    })
    toast('Changes discarded')
  }

  async function reload() {
    setReloading(true)
    const result = await refetch()
    setReloading(false)
    if (!result.isSuccess) return
    if (draft) setDraft({ ...draft, base: result.data })
    setStale(false)
    setMessage('')
  }

  function focusError() {
    requestAnimationFrame(() => form.current?.querySelector<HTMLElement>('[aria-invalid="true"]:enabled')?.focus())
  }

  function reject(error: unknown) {
    if (!(error instanceof ApiError)) {
      setMessage(error instanceof Error ? error.message : 'Couldn’t update hestia.yml.')
      return
    }
    if (error.status === 412 || error.status === 428) {
      setStale(true)
      if (error.status === 428) setMessage('The server requires a config revision. Reload and try again.')
      return
    }
    if (error.kind === 'invalid_config') {
      const incoming = error.body.errors
      if (incoming && typeof incoming === 'object') {
        const parsed = Object.entries(incoming).flatMap(([sid, detail]) =>
          typeof detail === 'string' ? [[sid, serviceIssues(sid, detail)] as const] : [],
        )
        setIssues(() => Object.fromEntries(parsed))
        if (parsed.some(([sid]) => sid === id)) focusError()
        else if (parsed.length) setMessage('Fix the service definitions marked in the picker.')
        else setMessage(error.message)
        return
      }
    }
    if (error.kind === 'edit_locked' && Array.isArray(error.body.fields) && error.body.fields.length) {
      setMessage(`${error.message}. Locked fields: ${error.body.fields.join(', ')}.`)
      return
    }
    setMessage(error.message)
  }

  async function write(write: Write, destination?: string) {
    setMessage('')
    try {
      const saved = await mutation.mutateAsync(write)
      await client.cancelQueries({ queryKey: keys.config })
      client.setQueryData(keys.config, saved)
      void client.invalidateQueries({ queryKey: keys.config })
      setDraft(null)
      setLocalErrors({})
      setStale(false)
      setIssues(() => ({}))
      toast(write.body ? 'Saved' : 'Service removed')
      if (destination) {
        navigatingAfterWrite.current = true
        try {
          await navigate(destination, { replace: true })
        } finally {
          navigatingAfterWrite.current = false
        }
      }
    } catch (error) {
      reject(error)
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    // Fields locked since they were edited (the edit level went down) aren't sent.
    const allowed = (field: Field) => tierAllowed(fieldTier(field, config.tiers), config.edit_level)
    const { body, errors } = buildDefinition(selected ? definitionForWrite(base, selected) : {}, edits, allowed)
    if (!selected) {
      if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(id))
        errors.id = 'Use 1–63 lowercase letters, digits or hyphens, starting with a letter or digit.'
      else if (Object.hasOwn(config.services, id)) errors.id = 'This service ID already exists.'
    }
    setLocalErrors(errors)
    if (Object.keys(errors).length) {
      focusError()
      return
    }
    await write({ id, revision: base.revision, body }, selected ? undefined : configId(id))
  }

  async function remove() {
    if (!selected || !canRemove) return
    if (!await ask({
      text: `Remove *${selected}* from hestia.yml? A running service will keep running and in-flight requests can finish.${dirty ? ' Your unsaved edits will be discarded.' : ''}`,
      buttons: [{ label: 'Cancel', value: false }, { label: 'Remove service', value: true, primary: true }],
    })) return
    await write({ id: selected, revision: base.revision }, '/config')
  }

  const canSave = dirty && live && !pending && !needsReload && !query.isError && !missing && (selected ? config.edit_level !== 'off' : canRoute)
  const canRemove = selected && live && !pending && !needsReload && !query.isError && !missing && canRoute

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
            {selected && canRoute && !missing && <button type="button" className="btn quiet" disabled={!canRemove} onClick={() => void remove()}><Icon name="trash" /> Remove service</button>}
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
          <div className="ffoot">
            {running && running !== base.revision ? (
              <span className="rev" title="The status line shows the running revision">
                Form revision <span className="mono">{base.revision.slice(0, 8)}</span>, running <span className="mono">{running.slice(0, 8)}</span>
              </span>
            ) : <span />}
            <div className="config-actions">
              <button type="button" className="btn quiet" disabled={!dirty || pending} onClick={() => void discard()}>Discard</button>
              <button className="btn ink notch" disabled={!canSave}>{mutation.isPending ? 'Saving…' : 'Save changes'}</button>
            </div>
          </div>
        </form>
      </div>
    </>
  )
}
