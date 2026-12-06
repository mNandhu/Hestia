import type { ReactNode } from 'react'
import { Icon } from '../ui/icon'
import { fieldTier, fieldValue, sections, tierAllowed, type ConfigView, type Definition, type Field, type Values } from './configModel'

export function ConfigField({ name, label, wide, hint, error, edited, disabledReasonId, children }: {
  name: string
  label: string
  wide?: string
  hint?: string
  error?: string
  edited?: boolean
  disabledReasonId?: string
  children: (props: { id: string; 'aria-invalid': boolean; 'aria-describedby'?: string }) => ReactNode
}) {
  const id = 'config-' + name
  return (
    <div className={`field${wide ? ' ' + wide : ''}${error ? ' bad' : ''}${edited ? ' edited' : ''}`}>
      <div className="config-field-label">
        <label htmlFor={id}>{label}</label>
        {edited && <span className="config-edited" id={id + '-edited'}>Edited</span>}
      </div>
      {children({
        id,
        'aria-invalid': Boolean(error),
        'aria-describedby': [error && id + '-err', disabledReasonId, hint && !error && id + '-help', edited && id + '-edited']
          .filter(Boolean).join(' ') || undefined,
      })}
      {error && <span id={id + '-err'} className="err">{error}</span>}
      {hint && <span id={id + '-help'} className="hint" hidden={!!error}>{hint}</span>}
    </div>
  )
}

function Control({ field, value, error, edited, disabled, disabledReasonId, change }: {
  field: Field
  value: string
  error?: string
  edited: boolean
  disabled: boolean
  disabledReasonId?: string
  change: (field: Field, value: string) => void
}) {
  return (
    <ConfigField name={field.key} label={field.label} wide={field.wide} hint={field.hint} error={error}
      edited={edited} disabledReasonId={disabledReasonId}>
      {props => {
        const common = { ...props, value, disabled }
        if (field.options) return (
          <select {...common} onChange={event => change(field, event.target.value)}>
            {!Object.hasOwn(field.options, value) && <option value={value}>{value}</option>}
            {Object.entries(field.options).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        )
        if (field.kind === 'argv') return (
          <textarea {...common} className="mono" rows={4} spellCheck={false} onChange={event => change(field, event.target.value)} />
        )
        return (
          <input {...common} className={field.mono || field.kind === 'env' || field.kind === 'codes' ? 'mono' : undefined}
            inputMode={field.kind === 'number' ? 'decimal' : field.kind === 'integer' ? 'numeric' : undefined}
            spellCheck={false} autoComplete="off" onChange={event => change(field, event.target.value)} />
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
  const driver = edits.driver ?? base.driver ?? 'none'
  return sections.map(section => {
    const locked = !tierAllowed(section.tier, config.edit_level)
    const descId = `config-${section.tier}-desc`
    const driverNoteId = `config-${section.tier}-driver-note`
    const showDriverNote = !locked && driver === 'none' && section.fields.some(field => field.driverOnly)
    return (
      <section className="sec" key={section.tier}>
        <h2>{section.title} {locked && <span className="lock"><Icon name="lock" /> Locked</span>}</h2>
        <p className="desc" id={descId}>
          {locked
            ? <>The server uses <span className="mono">HESTIA_CONFIG_EDITS={config.edit_level}</span>. Edit hestia.yml to change these fields.</>
            : section.description}
          {showDriverNote && <span className="config-driver-note" id={driverNoteId}>
            {section.tier === 'tuning'
              ? 'Sleep and lifecycle limits require the command driver.'
              : edits.driver === 'none'
                ? 'Saving removes the lifecycle commands and limits for this service.'
                : 'Services that are not managed do not run lifecycle commands.'}
          </span>}
        </p>
        <div className="fields">
          {section.tier === 'routing' && setId && (
            <ConfigField name="id" label="Service ID" error={errors.id} wide="s3" hint="Use lowercase letters, digits and hyphens."
              edited={id !== ''} disabledReasonId={locked ? descId : undefined}>
              {props => <input {...props} className="mono" value={id} disabled={disabled || locked}
                autoComplete="off" spellCheck={false} onChange={event => setId(event.target.value)} />}
            </ConfigField>
          )}
          {section.fields.map(field => {
            const tier = fieldTier(field, config.tiers)
            const needsDriver = field.driverOnly && driver === 'none'
            return <Control key={field.key} field={field} value={edits[field.key] ?? fieldValue(base, field)}
              error={errors[field.key]} edited={Object.hasOwn(edits, field.key)}
              disabled={disabled || needsDriver || !tierAllowed(tier, config.edit_level)}
              disabledReasonId={locked ? descId : needsDriver && showDriverNote ? driverNoteId : undefined} change={change} />
          })}
        </div>
      </section>
    )
  })
}
