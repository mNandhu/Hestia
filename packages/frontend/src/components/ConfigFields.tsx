import { useState, type ReactNode } from 'react'
import { Icon } from '../ui/icon'
import {
  advanced, describeService, fieldTier, fieldValue, findField, isSet, needsDriver, notInForm, sections, tierAllowed,
  type ConfigView, type Definition, type Field, type Section, type Values,
} from './configModel'
import { joinSeconds, splitSeconds, type Unit } from './duration'

type ControlProps = { id: string; 'aria-invalid': boolean; 'aria-describedby'?: string }

const LOCKED_ID = 'config-locked'

/** One setting: its name and what it does on the left, the control on the right. */
export function ConfigField({ name, label, hint, error, edited, locked, group, children }: {
  name: string
  label: string
  hint?: string
  error?: string
  edited?: boolean
  locked?: boolean
  /** The control is several inputs (radios): label them as a group. */
  group?: boolean
  children: (props: ControlProps) => ReactNode
}) {
  const id = 'config-' + name
  const describedBy = [error && id + '-err', locked && LOCKED_ID, hint && id + '-help', edited && id + '-edited']
    .filter(Boolean).join(' ') || undefined
  return (
    <div className={`field setting${error ? ' bad' : ''}${edited ? ' edited' : ''}`}
      {...group && { role: 'radiogroup', 'aria-labelledby': id + '-label', 'aria-describedby': describedBy }}>
      <div className="setting-about">
        <div className="config-field-label">
          {group ? <span className="setting-name" id={id + '-label'}>{label}</span> : <label htmlFor={id}>{label}</label>}
          {locked && <span className="setting-lock" title="Read-only: edit hestia.yml"><Icon name="lock" /></span>}
          {edited && <span className="config-edited" id={id + '-edited'}>Edited</span>}
        </div>
        {hint && <span id={id + '-help'} className="hint">{hint}</span>}
      </div>
      <div className="setting-control">
        {children({ id, 'aria-invalid': Boolean(error), 'aria-describedby': describedBy })}
        {error && <span id={id + '-err'} className="err">{error}</span>}
      </div>
    </div>
  )
}

function DurationInput({ props, value, label, disabled, empty, change }: {
  props: ControlProps
  value: string
  label: string
  disabled: boolean
  empty?: string
  change: (value: string) => void
}) {
  // The unit is the form's own: keep it while typing, and start over when the value changes from outside
  // (discard, reload).
  const [shown, setShown] = useState(() => ({ value, ...splitSeconds(value) }))
  const current = shown.value === value ? shown : { value, ...splitSeconds(value) }
  function update(text: string, unit: Unit) {
    const next = joinSeconds(text, unit)
    setShown({ value: next, text, unit })
    change(next)
  }
  return (
    <div className="duration">
      <input {...props} value={current.text} disabled={disabled} placeholder={empty} inputMode="decimal"
        autoComplete="off" onChange={event => update(event.target.value, current.unit)} />
      <select aria-label={`${label}, unit`} value={current.unit} disabled={disabled}
        onChange={event => update(current.text, event.target.value as Unit)}>
        <option value="s">seconds</option>
        <option value="min">minutes</option>
        <option value="h">hours</option>
      </select>
    </div>
  )
}

const drivers = [
  { value: 'none', title: 'Proxy only', text: 'Requests are forwarded. The service is managed externally.' },
  { value: 'command', title: 'Commands', text: 'Start and stop commands run on request and when idle.' },
  { value: 'docker', title: 'Docker container', text: 'An existing container is started on request and stopped when idle.' },
  { value: 'process', title: 'Local process', text: 'A command runs on the gateway host while the service is in use.' },
]
const httpDriver = { value: 'http', title: 'HTTP requests', text: 'Configured requests start and stop the service. The requests are defined in hestia.yml.' }

function DriverChoice({ props, value, disabled, change }: {
  props: ControlProps
  value: string
  disabled: boolean
  change: (value: string) => void
}) {
  return (
    <div className="choices">
      {(value === 'http' ? [...drivers, httpDriver] : drivers).map(driver => (
        <label className="choice" key={driver.value}>
          <input type="radio" name="config-driver" value={driver.value} checked={value === driver.value} disabled={disabled}
            aria-invalid={props['aria-invalid']} aria-describedby={`${props.id}-${driver.value}`} onChange={() => change(driver.value)} />
          <span><b>{driver.title}</b><span className="hint" id={`${props.id}-${driver.value}`}>{driver.text}</span></span>
        </label>
      ))}
    </div>
  )
}

function Control({ field, value, error, edited, locked, disabled, change }: {
  field: Field
  value: string
  error?: string
  edited: boolean
  locked: boolean
  disabled: boolean
  change: (field: Field, value: string) => void
}) {
  const set = (next: string) => change(field, next)
  return (
    <ConfigField name={field.key} label={field.label} hint={field.hint} error={error} edited={edited} locked={locked}
      group={field.key === 'driver'}>
      {props => {
        if (field.key === 'driver') return <DriverChoice props={props} value={value} disabled={disabled} change={set} />
        if (field.kind === 'duration') {
          return <DurationInput props={props} value={value} label={field.label} disabled={disabled} empty={field.empty} change={set} />
        }
        const common = { ...props, value, disabled }
        if (field.options) return (
          <select {...common} onChange={event => set(event.target.value)}>
            {!Object.hasOwn(field.options, value) && <option value={value}>{value}</option>}
            {Object.entries(field.options).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        )
        if (field.kind === 'argv') return (
          <textarea {...common} className="mono" rows={1} spellCheck={false} placeholder={field.empty}
            onChange={event => set(event.target.value)} />
        )
        const mono = field.mono || field.kind === 'env' || field.kind === 'nodes' || field.kind === 'codes'
        return (
          <input {...common} className={`${mono ? 'mono' : ''}${field.kind === 'integer' ? ' short' : ''}`} placeholder={field.empty}
            inputMode={field.kind === 'integer' ? 'numeric' : undefined}
            spellCheck={false} autoComplete="off" onChange={event => set(event.target.value)} />
        )
      }}
    </ConfigField>
  )
}

export function ConfigFields({ config, base, edits, id, setId, errors, disabled, change }: {
  config: ConfigView
  base: Definition
  edits: Values
  id: string
  setId?: (id: string) => void
  errors: Values
  disabled: boolean
  change: (field: Field, value: string) => void
}) {
  const value = (field: Field) => edits[field.key] ?? fieldValue(base, field, config.defaults)
  const driver = value(findField('driver'))
  const locked = (field: Field) => !tierAllowed(fieldTier(field, config.tiers), config.edit_level)
  const anyLocked = !tierAllowed('exec', config.edit_level)
  const applies = (field: Field) => !needsDriver(field, driver, base)
    && (field.key !== 'ask_node' || value(field) === 'true' || value(findField('nodes')).trim() !== '')
    && (field.key !== 'idle_command_after_s' || value(field) !== '' || value(findField('idle_command')).trim() !== '')
  // A setting that doesn't apply is left out, unless the server complains about it.
  const shown = (section: Section) => section.fields.filter(field => applies(field) || Object.hasOwn(errors, field.key))
  const controls = (section: Section) => shown(section).map(field => (
    <Control key={field.key} field={field} value={value(field)} error={errors[field.key]}
      edited={Object.hasOwn(edits, field.key)} locked={locked(field)} disabled={disabled || locked(field)} change={change} />
  ))
  const summary = describeService(value, driver)
  const extra = notInForm(base)
  const more = shown(advanced)
  const changed = more.filter(field => isSet(field, value(field), config.defaults))
  const moreErrors = more.some(field => Object.hasOwn(errors, field.key))
  const [open, setOpen] = useState(false)

  return (
    <>
      {(summary || anyLocked) && (
        <div className="sec config-summary">
          {summary && <p>{summary}</p>}
          {anyLocked && (
            <p className="config-locked" id={LOCKED_ID}>
              <Icon name="lock" /> <span>{config.edit_level === 'off' ? 'All settings' : 'Settings marked with a lock'} are
                read-only (<span className="mono">HESTIA_CONFIG_EDITS={config.edit_level}</span>). Edit hestia.yml to change them.</span>
            </p>
          )}
        </div>
      )}
      {sections.map(section => {
        const fields = controls(section)
        if (!fields.length) return null
        return (
          <section className="sec" key={section.id}>
            <h2>{section.title}</h2>
            {section.id === 'address' && setId && (
              <ConfigField name="id" label="Service ID" error={errors.id} hint="Used in the path /services/<id>/. Lowercase letters, digits and hyphens."
                edited={id !== ''} locked={!tierAllowed('routing', config.edit_level)}>
                {props => <input {...props} className="mono" value={id} disabled={disabled || !tierAllowed('routing', config.edit_level)}
                  autoComplete="off" spellCheck={false} onChange={event => setId(event.target.value)} />}
              </ConfigField>
            )}
            {fields}
            {section.id === 'address' && extra.length > 0 && (
              <p className="config-extra">Additional settings in hestia.yml: {extra.map((key, index) => <span key={key}>{index > 0 && ', '}<span className="mono">{key}</span></span>)}. These are preserved when saving.</p>
            )}
            {section.id === 'run' && edits.driver !== undefined && base.driver != null && base.driver !== 'none' && (
              <p className="config-extra">Saving removes the settings of this service that do not apply to the selected option.</p>
            )}
            {section.id === 'run' && (driver === 'command' || driver === 'process') && (
              <p className="config-extra">Commands run without a shell. Variables, pipes and <span className="mono">&amp;&amp;</span> require a quoted <span className="mono">ssh</span> or <span className="mono">sh -c</span> argument.</p>
            )}
          </section>
        )
      })}
      <details className="sec config-advanced" open={open || moreErrors} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary>
          <h2>{advanced.title}</h2>
          <span className="desc">{changed.length ? `Modified: ${changed.map(field => field.label).join(', ')}` : advanced.description}</span>
        </summary>
        {controls(advanced)}
      </details>
    </>
  )
}
