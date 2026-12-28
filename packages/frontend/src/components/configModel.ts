import type { Schemas } from '../api/client'
import type { ConfigSnapshot } from '../api/queries'

export type ConfigView = Schemas['ConfigView']
export type Definition = ConfigView['services'][string]
export type Tier = ConfigView['tiers'][string]
export type Values = Record<string, string>
/** Server rejections for one service: by form field key, plus messages about the service as a whole. */
export type Issues = { fields: Values; service: string[] }
export type Field = {
  key: string
  label: string
  kind?: 'number' | 'integer' | 'argv' | 'codes' | 'env'
  fallback?: string
  nullable?: boolean
  /** Empty means the same as leaving the key out: remove it rather than write `null` (only fields whose null
   * isn't a choice of its own, unlike `idle_timeout_s: null` = never sleep). */
  unset?: boolean
  driverOnly?: boolean
  /** Also used by a `tunnel:` command (D30), so it applies with driver none when the service has one. */
  tunnelToo?: boolean
  wide?: 's2' | 's3'
  mono?: boolean
  hint?: string
  options?: Record<string, string>
}

export const sections: { tier: Tier; title: string; description: string; fields: Field[] }[] = [
  {
    tier: 'tuning',
    title: 'Sleep and limits',
    description: 'Changes here apply to the running service right away. Disabling HTTP probing can change readiness.',
    fields: [
      { key: 'idle_timeout_s', label: 'Sleep after idle (s)', kind: 'number', fallback: '900', nullable: true, driverOnly: true, hint: 'Leave empty to never sleep.' },
      { key: 'idle_command_after_s', label: 'Idle command after (s)', kind: 'number', nullable: true, unset: true, driverOnly: true, hint: 'Runs the idle command once after this long idle. Must be shorter than the sleep time.' },
      { key: 'start_timeout_s', label: 'Start timeout (s)', kind: 'number', fallback: '120', driverOnly: true },
      { key: 'max_waiting', label: 'Queue limit', kind: 'integer', fallback: '100', driverOnly: true },
      { key: 'health_path', label: 'Health path', fallback: '/', nullable: true, mono: true, hint: 'Leave empty to disable HTTP probing.' },
      { key: 'health_ok_status', label: 'Healthy status codes', kind: 'codes', nullable: true, unset: true, hint: 'A JSON list such as [200, 204]. Leave empty for any 2xx.' },
      { key: 'timeouts.read_s', label: 'Read timeout (s)', kind: 'number', fallback: '600', nullable: true, hint: 'Leave empty for no read timeout.' },
      { key: 'timeouts.connect_s', label: 'Connect timeout (s)', kind: 'number', fallback: '10' },
      { key: 'command_timeout_s', label: 'Command timeout (s)', kind: 'number', fallback: '60', driverOnly: true },
      { key: 'stop_confirm_s', label: 'Stop confirmation (s)', kind: 'number', fallback: '15', driverOnly: true },
      { key: 'stopped_exit_codes', label: 'Stopped exit codes', kind: 'codes', fallback: '[3]', driverOnly: true, hint: 'A JSON list of status command exit codes.' },
    ],
  },
  {
    tier: 'routing',
    title: 'Routing',
    description: "Hestia won't change these while the service is busy.",
    fields: [
      { key: 'upstream', label: 'Upstream', mono: true, wide: 's2' },
      { key: 'port', label: 'Own port', kind: 'integer', nullable: true, unset: true, hint: 'Also serve it at the root of this port on Hestia, for apps that break under /services/<id>/. Leave empty for none.' },
      {
        key: 'readiness', label: 'Ready when', nullable: true, unset: true,
        options: {
          '': 'Automatic', http: 'Health path answers', tcp: 'Port accepts connections',
          command: 'Status command exits 0', none: 'Start command exits 0',
        },
        hint: 'Automatic uses HTTP with a health path and TCP without one.',
      },
    ],
  },
  {
    tier: 'exec',
    title: 'Commands',
    description: 'Hestia passes each item in a command list as a separate argument.',
    fields: [
      { key: 'driver', label: 'Driver', fallback: 'none', options: { none: 'none', command: 'command' } },
      { key: 'env', label: 'Environment passed', kind: 'env', fallback: '[]', driverOnly: true, tunnelToo: true, wide: 's2', hint: 'A JSON list of variable names, such as ["PATH"].' },
      { key: 'start', label: 'Start', kind: 'argv', nullable: true, unset: true, driverOnly: true, wide: 's3', hint: 'A JSON list such as ["systemctl", "start", "my-service"].' },
      { key: 'stop', label: 'Stop', kind: 'argv', nullable: true, unset: true, driverOnly: true, wide: 's3' },
      { key: 'status', label: 'Status', kind: 'argv', nullable: true, unset: true, driverOnly: true, wide: 's3', hint: 'Leave empty for no status command.' },
      { key: 'idle_command', label: 'Idle command', kind: 'argv', nullable: true, unset: true, driverOnly: true, wide: 's3', hint: 'A lighter step before sleep, such as freeing GPU memory. Set its delay under Sleep and limits.' },
      { key: 'ssh_agent', label: 'Pass SSH agent', fallback: 'false', driverOnly: true, tunnelToo: true, options: { false: 'No', true: 'Yes' } },
    ],
  },
]

const fields = sections.flatMap(section => section.fields)

/** True if `key` (`timeouts.read_s`) is a form field. */
export const isFieldKey = (key: string) => fields.some(field => field.key === key)
const sectionTier = new Map(sections.flatMap(section => section.fields.map(field => [field.key, section.tier] as const)))

/** The field's edit tier: the server's per-key tier, else its section's. */
export const fieldTier = (field: Field, tiers: ConfigView['tiers']): Tier => {
  const key = field.key.split('.')[0]
  return (Object.hasOwn(tiers, key) ? tiers[key] : undefined) ?? sectionTier.get(field.key) ?? 'exec'
}

/** A driver-only field that doesn't apply under `driver`. `env` and `ssh_agent` still do on a service with a
 * tunnel. */
export const needsDriver = (field: Field, driver: string, definition: Definition) =>
  !!field.driverOnly && driver === 'none' && !(field.tunnelToo && definition.tunnel != null)

export function dropDriverEdits(edits: Values, definition: Definition) {
  for (const field of fields) {
    if (needsDriver(field, 'none', definition)) delete edits[field.key]
  }
}
const tierOrder = ['off', 'tuning', 'routing', 'exec']

export const tierAllowed = (tier: Tier, level: ConfigView['edit_level']) =>
  tierOrder.indexOf(tier) <= tierOrder.indexOf(level)

export const configId = (id: string) => '/config/' + encodeURIComponent(id)

function asDefinition(value: unknown): Definition | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) && !(value instanceof NumberLiteral)
    ? value as Definition
    : undefined
}

export function fieldValue(definition: Definition, field: Field): string {
  const [key, child] = field.key.split('.')
  const raw = child ? asDefinition(definition[key])?.[child] : definition[key]
  if (raw === undefined) return field.fallback ?? ''
  if (raw === null && field.nullable) return ''
  if (field.key === 'health_path' && raw === '') return '/'
  if (field.kind === 'argv') return JSON.stringify(raw, null, 2)
  return typeof raw === 'string' ? raw : JSON.stringify(raw)
}

function parseValue(field: Field, value: string): unknown {
  if (field.nullable && value === '') return null
  switch (field.kind) {
    case 'number':
    case 'integer': {
      const number = Number(value)
      if (!value.trim() || !Number.isFinite(number) || (field.kind === 'integer' && !Number.isSafeInteger(number))) {
        throw new Error(field.kind === 'integer' ? 'Enter a whole number.' : 'Enter a number.')
      }
      return number
    }
    case 'argv':
    case 'codes':
    case 'env': {
      let list: unknown
      try {
        list = JSON.parse(value)
      } catch {
        throw new Error('Enter a valid JSON list.')
      }
      if (!Array.isArray(list)) throw new Error('Enter a JSON list.')
      if (field.kind === 'codes' && !list.every(Number.isSafeInteger)) throw new Error('Enter a list of whole numbers.')
      if (field.kind === 'argv' && !list.every(item => typeof item === 'string')) throw new Error('Enter each argument as a quoted string.')
      if (field.kind === 'env' && !list.every(item => typeof item === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(item))) {
        throw new Error('Enter variable names only. Values come from Hestia’s environment.')
      }
      return list
    }
    default:
      return field.key === 'ssh_agent' ? value === 'true' : value
  }
}

/** The definition to write: `base` with `edits` applied. Edits to fields `allowed` rejects (locked since they
 * were made, e.g. the edit level went down) are left out, not sent to fail. */
export function buildDefinition(base: Definition, edits: Values, allowed: (field: Field) => boolean = () => true) {
  const body = { ...base }
  const errors: Values = {}
  const driver = edits.driver ?? base.driver ?? 'none'
  for (const field of fields) {
    const [key, child] = field.key.split('.')
    if (needsDriver(field, driver, base) && edits.driver === 'none') {
      delete body[key]
      continue
    }
    if (!Object.hasOwn(edits, field.key) || !allowed(field)) continue
    try {
      const value = parseValue(field, edits[field.key])
      if (value === null && field.unset) {
        if (child) {
          const rest = { ...asDefinition(body[key]) }
          delete rest[child]
          body[key] = rest
        } else delete body[key]
      } else if (child) body[key] = { ...asDefinition(body[key]), [child]: value }
      else body[key] = value
    } catch (error) {
      errors[field.key] = (error as Error).message
    }
  }
  return { body, errors }
}

class NumberLiteral {
  readonly source: string
  constructor(source: string) {
    this.source = source
  }
}

// FastAPI distinguishes JSON integers and floats in the YAML writer. Retain
// original number literals, including integers beyond JavaScript's safe range.
// Skip complete JSON strings so quoted numbers and command arguments stay intact.
const stringsAndNumbers = /"(?:[^"\\]|\\.)*"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/g

export function definitionForWrite(snapshot: ConfigSnapshot, id: string): Definition {
  const plain = JSON.stringify(snapshot.services)
  let marker = '_number_'
  while (plain.includes(marker)) marker += '_'
  const tagged = snapshot.raw.replace(stringsAndNumbers, token =>
    token.startsWith('"') ? token : JSON.stringify(marker + token),
  )
  const wire: ConfigView = JSON.parse(tagged, (_key, value: unknown) =>
    typeof value === 'string' && value.startsWith(marker)
      ? new NumberLiteral(value.slice(marker.length))
      : value,
  )
  return Object.hasOwn(wire.services, id) ? wire.services[id] : {}
}

export function serializeDefinition(value: unknown): string {
  if (value instanceof NumberLiteral) return value.source
  if (Array.isArray(value)) return '[' + value.map(serializeDefinition).join(',') + ']'
  const mapping = asDefinition(value)
  if (mapping) return '{' + Object.entries(mapping).map(([key, child]) =>
    JSON.stringify(key) + ':' + serializeDefinition(child),
  ).join(',') + '}'
  return JSON.stringify(value)
}
