/**
 * The Config page's draft policy, without React: what the form is based on, what was edited, when the draft
 * is stale, whether it can be saved, the body that gets written, and what each kind of rejection means.
 * `Config.tsx` owns routing, dialogs and rendering; it feeds this module's reducer and reads its selectors.
 */
import { ApiError } from '../api/client'
import type { ConfigSnapshot } from '../api/queries'
import {
  buildDefinition, definitionForWrite, dropDriverEdits, fieldTier, fieldValue, isFieldKey, tierAllowed,
  type Definition, type Field, type Issues, type Values,
} from './configModel'

/** What the user is editing: a form based on `base` (the snapshot it was opened from), with `edits` in field text. */
export type Draft = { base: ConfigSnapshot; id: string; edits: Values }

export type DraftState = {
  draft: Draft | null
  /** The server said the revision is behind (412/428): reload before saving. */
  stale: boolean
  /** Errors found before sending (bad number, a taken id). By field key. */
  localErrors: Values
  /** A page-level message: a failed write, or a hint about one. */
  message: string
}

export const emptyDraft: DraftState = { draft: null, stale: false, localErrors: {}, message: '' }
export const noIssues: Issues = { fields: {}, service: [] }

/** Where the form stands against the latest read. `selected` is the route's service (`undefined` = Add service). */
export type Context = { config: ConfigSnapshot; selected: string | undefined }

export type DraftAction =
  | (Context & { type: 'edit'; field: Field; value: string })
  | (Context & { type: 'editId'; value: string })
  | { type: 'discard' }
  /** A fresh read arrived: rebase the draft on it. The edits stay. */
  | { type: 'reload'; snapshot: ConfigSnapshot }
  | { type: 'write' }
  | { type: 'saved' }
  | { type: 'rejected'; rejection: Rejection }
  | { type: 'localErrors'; errors: Values }

export function draftReducer(state: DraftState, action: DraftAction): DraftState {
  switch (action.type) {
    case 'edit': {
      const { base, id, edits, definition } = view(state, action)
      const next = { ...edits }
      if (action.value === fieldValue(definition, action.field, base.defaults)) delete next[action.field.key]
      else next[action.field.key] = action.value
      // Back to no driver: the command fields that only apply with one go too.
      if (action.field.key === 'driver' && action.value === 'none' && !Object.hasOwn(next, 'driver')) dropDriverEdits(next, definition)
      return touched({
        ...state,
        draft: Object.keys(next).length || id !== (action.selected ?? '') ? { base, id, edits: next } : null,
      }, action.field.key)
    }
    case 'editId': {
      const { base, edits } = view(state, action)
      return touched({
        ...state,
        draft: action.value || Object.keys(edits).length ? { base, id: action.value, edits } : null,
      }, 'id')
    }
    case 'discard':
      // Staleness is about the file, not the edits: throwing them away doesn't fix it.
      return { ...emptyDraft, stale: state.stale }
    case 'reload':
      return { ...state, draft: state.draft && { ...state.draft, base: action.snapshot }, stale: false, message: '' }
    case 'write':
      return { ...state, message: '' }
    case 'saved':
      return emptyDraft
    case 'rejected':
      return { ...state, stale: state.stale || action.rejection.stale, message: action.rejection.message }
    case 'localErrors':
      return { ...state, localErrors: action.errors }
  }
}

/** The user changed `key`: its error described the old value, and the page message may have too. */
function touched(state: DraftState, key: string): DraftState {
  const localErrors = { ...state.localErrors }
  delete localErrors[key]
  return { ...state, localErrors, message: '' }
}

export type View = {
  base: ConfigSnapshot
  id: string
  edits: Values
  /** The saved definition the form shows (`{}` for a new or missing service). */
  definition: Definition
  dirty: boolean
  /** The route names a service the file doesn't have. */
  missing: boolean
  /** The draft was opened from a file that has since changed (here or, per the live stream, on disk). */
  staleDraft: boolean
  needsReload: boolean
}

export function view(state: DraftState, { config, selected }: Context, liveRevision?: string | null): View {
  const { draft } = state
  const base = draft?.base ?? config
  const edits = draft?.edits ?? {}
  const dirty = Boolean(draft && (draft.id !== (selected ?? '') || Object.keys(edits).length))
  const staleDraft = dirty && (
    base.revision !== config.revision
    || Boolean(liveRevision && liveRevision !== base.revision && liveRevision !== base.running_revision)
  )
  return {
    base,
    id: selected ?? draft?.id ?? '',
    edits,
    definition: selected && Object.hasOwn(base.services, selected) ? base.services[selected] : {},
    dirty,
    missing: selected !== undefined && !Object.hasOwn(config.services, selected),
    staleDraft,
    needsReload: state.stale || staleDraft,
  }
}

/** What stops a write besides the draft itself: the connection, a write or reload in flight, a failed read. */
export type Busy = { live: boolean; pending: boolean; readFailed: boolean }

export const canRoute = (config: ConfigSnapshot) => tierAllowed('routing', config.edit_level)

function writable(v: View, busy: Busy) {
  return busy.live && !busy.pending && !v.needsReload && !busy.readFailed && !v.missing
}

export function canSave(v: View, ctx: Context, busy: Busy): boolean {
  return v.dirty && writable(v, busy) && (ctx.selected ? ctx.config.edit_level !== 'off' : canRoute(ctx.config))
}

export function canRemove(v: View, ctx: Context, busy: Busy): boolean {
  return Boolean(ctx.selected) && writable(v, busy) && canRoute(ctx.config)
}

const ID_PATTERN = /^[a-z0-9][a-z0-9-]{0,62}$/

export type Write = { id: string; revision: string; body?: Definition }

/** The PUT to send, or the errors to show instead. Fields locked since they were edited (the edit level went
 * down) are not sent. */
export function prepareWrite(v: View, { config, selected }: Context): { write: Write } | { errors: Values } {
  const allowed = (field: Field) => tierAllowed(fieldTier(field, config.tiers), config.edit_level)
  const { body, errors } = buildDefinition(selected ? definitionForWrite(v.base, selected) : {}, v.edits, allowed)
  if (!selected) {
    if (!ID_PATTERN.test(v.id)) errors.id = 'Use 1–63 lowercase letters, digits or hyphens, starting with a letter or digit.'
    else if (Object.hasOwn(config.services, v.id)) errors.id = 'This service ID already exists.'
  }
  return Object.keys(errors).length ? { errors } : { write: { id: v.id, revision: v.base.revision, body } }
}

/** What a failed write means for the page. */
export type Rejection = {
  /** The revision is behind: reload before trying again. */
  stale: boolean
  message: string
  /** Per service, by form field. Set only for a 422 `invalid_config`; replaces what was shown. */
  issues: Record<string, Issues> | null
  /** The failure is on the open service's fields: move focus to the first. */
  focus: boolean
}

/** `id` is the service open in the form. */
export function reject(error: unknown, id: string): Rejection {
  const plain = (message: string): Rejection => ({ stale: false, message, issues: null, focus: false })
  if (!(error instanceof ApiError)) return plain(error instanceof Error ? error.message : 'Couldn’t update hestia.yml.')

  if (error.status === 412 || error.status === 428) {
    return {
      ...plain(error.status === 428 ? 'The server requires a config revision. Reload and try again.' : ''),
      stale: true,
    }
  }
  if (error.kind === 'invalid_config') {
    const issues = issuesFromBody(error.body)
    if (issues) {
      const any = Object.keys(issues).length > 0
      const mine = Object.hasOwn(issues, id)
      return {
        stale: false,
        message: any && !mine ? 'Fix the service definitions marked in the picker.' : any ? '' : error.message,
        issues,
        focus: mine,
      }
    }
  }
  if (error.kind === 'edit_locked' && Array.isArray(error.body.fields) && error.body.fields.length) {
    return plain(`${error.message}. Locked fields: ${error.body.fields.join(', ')}.`)
  }
  return plain(error.message)
}

type WireIssue = { loc: string[]; msg: string }

const isWireIssue = (value: unknown): value is WireIssue => {
  if (!value || typeof value !== 'object') return false
  const { loc, msg } = value as Partial<WireIssue>
  return Array.isArray(loc) && loc.every(part => typeof part === 'string') && typeof msg === 'string'
}

/** The 422 body's `issues` (`{service id: [{loc, msg}]}`) as form issues. A service that has only the flat
 * `errors` text (an older server) gets that as one service-level message. Null if the body has neither. */
function issuesFromBody(body: Record<string, unknown>): Record<string, Issues> | null {
  const structured = record(body.issues)
  const flat = record(body.errors)
  if (!structured && !flat) return null
  // Pairs, not assignment: a hand-edited id such as `__proto__` must stay an own key.
  const entries: [string, Issues][] = []
  for (const sid of new Set([...Object.keys(flat ?? {}), ...Object.keys(structured ?? {})])) {
    const found = structured && Object.hasOwn(structured, sid) ? structured[sid] : undefined
    if (Array.isArray(found) && found.every(isWireIssue)) entries.push([sid, placeIssues(found)])
    else if (flat && Object.hasOwn(flat, sid) && typeof flat[sid] === 'string') entries.push([sid, { fields: {}, service: [flat[sid]] }])
  }
  return Object.fromEntries(entries)
}

const record = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null

/** An issue belongs to a field if its location, without list indices, is that field's key. Anything else
 * (a model-level error, a key the form doesn't have) is shown for the service as a whole. */
export function placeIssues(found: WireIssue[]): Issues {
  const issues: Issues = { fields: {}, service: [] }
  for (const { loc, msg } of found) {
    // A segment with a dot of its own is a literal dotted YAML key (`timeouts.read_s: 15` at the top), not
    // the nested field: it stays at service level.
    const key = loc.some(part => part.includes('.')) ? '' : loc.filter(part => !/^\d+$/.test(part)).join('.')
    if (key && isFieldKey(key)) {
      const previous = issues.fields[key]
      issues.fields[key] = previous ? previous + '; ' + msg : msg
    } else issues.service.push(loc.length ? `${loc.join('.')}: ${msg}` : msg)
  }
  return issues
}

// Server issues by service id, kept above the editor so they outlive it (the picker counts them).

/** `all` without the error on one field of `id`. */
export function withoutFieldIssue(all: Record<string, Issues>, id: string, key: string): Record<string, Issues> {
  if (!Object.hasOwn(all, id) || !Object.hasOwn(all[id].fields, key)) return all
  const fields = { ...all[id].fields }
  delete fields[key]
  return { ...all, [id]: { ...all[id], fields } }
}

/** `all` without anything about `id`. */
export function withoutIssues(all: Record<string, Issues>, id: string): Record<string, Issues> {
  if (!Object.hasOwn(all, id)) return all
  const next = { ...all }
  delete next[id]
  return next
}
