import type { Schemas } from '../api/client'
import type { ConfigSnapshot } from '../api/queries'
import { formatArgv, parseArgv } from './argv'
import { spokenSeconds } from './duration'

export type ConfigView = Schemas['ConfigView']
export type Definition = ConfigView['services'][string]
export type Tier = ConfigView['tiers'][string]
export type Values = Record<string, string>
/** Server rejections for one service: by form field key, plus messages about the service as a whole. */
export type Issues = { fields: Values; service: string[] }
export type Field = {
  key: string
  /** Edit tier when the server doesn't list the key. */
  tier: Tier
  label: string
  /** `duration`: seconds in hestia.yml, a number and a unit in the form. */
  kind?: 'duration' | 'integer' | 'argv' | 'codes' | 'env' | 'nodes'
  nullable?: boolean
  /** Empty means the same as leaving the key out: remove it rather than write `null` (only fields whose null
   * isn't a choice of its own, unlike `idle_timeout_s: null` = never sleep). */
  unset?: boolean
  driverOnly?: boolean
  /** Of the drivers, the ones that use it (all of them when left out). */
  drivers?: string[]
  /** Also used by a `tunnel:` (D30) or `logs:` (D39) command, so it applies with driver none when the service
   * has one. */
  tunnelToo?: boolean
  mono?: boolean
  hint?: string
  /** What an empty field means, shown in it. */
  empty?: string
  options?: Record<string, string>
}

export type Section = { id: string; title: string; description?: string; fields: Field[] }

/** Grouped by what the user is deciding, not by edit tier (the server's concern: `fieldTier`). */
export const sections: Section[] = [
  {
    id: 'address',
    title: 'Address',
    fields: [
      { key: 'upstream', tier: 'routing', label: 'Upstream', mono: true, empty: 'http://host:8080', hint: 'Base URL of the service.' },
      { key: 'port', tier: 'routing', label: 'Dedicated port', kind: 'integer', nullable: true, unset: true, empty: 'None', hint: 'Serves the application at the root of a separate port, for applications that do not support the /services/<id>/ path.' },
    ],
  },
  {
    id: 'run',
    title: 'Lifecycle',
    fields: [
      { key: 'driver', tier: 'exec', label: 'Management' },
      { key: 'nodes', tier: 'exec', label: 'Nodes', kind: 'nodes', driverOnly: true, drivers: ['command'], empty: 'None', hint: 'Optional. Machines on which the service can run, one at a time, for example node1, node2. In commands, {node} is replaced with the selected machine.' },
      { key: 'ask_node', tier: 'tuning', label: 'Node selection', driverOnly: true, drivers: ['command'], options: { false: 'Use the last node', true: 'Ask in the browser' }, hint: 'Applies when the page of a stopped service is opened in a browser. Other requests always use the last node, or the first option of the selection command.' },
      { key: 'choose', tier: 'exec', label: 'Selection command', kind: 'argv', nullable: true, unset: true, driverOnly: true, drivers: ['command', 'process'], empty: 'None', hint: 'Optional. Selects the node and arguments before each start. Prints lines such as node=node1 and reason=8 GB free, with a blank line between options and the best option first.' },
      { key: 'start', tier: 'exec', label: 'Start command', kind: 'argv', nullable: true, unset: true, driverOnly: true, drivers: ['command'], hint: 'Must exit once the service has been launched.' },
      { key: 'stop', tier: 'exec', label: 'Stop command', kind: 'argv', nullable: true, unset: true, driverOnly: true, drivers: ['command'] },
      { key: 'status', tier: 'exec', label: 'Status command', kind: 'argv', nullable: true, unset: true, driverOnly: true, drivers: ['command', 'http'], empty: 'None', hint: 'Optional. Exit code 0 indicates that the service is running.' },
      { key: 'container', tier: 'exec', label: 'Container', nullable: true, unset: true, driverOnly: true, drivers: ['docker'], mono: true, hint: 'Name or ID of an existing container.' },
      { key: 'docker_host', tier: 'exec', label: 'Docker host', driverOnly: true, drivers: ['docker'], mono: true, hint: 'Docker Engine address: unix:///path/to/socket or tcp://host:port.' },
      { key: 'run', tier: 'exec', label: 'Command', kind: 'argv', nullable: true, unset: true, driverOnly: true, drivers: ['process'], hint: 'Runs in the foreground on the gateway host and ends with the gateway.' },
      { key: 'logs', tier: 'exec', label: 'Log command', kind: 'argv', nullable: true, unset: true, empty: 'None', hint: 'Optional. Prints recent log lines and exits, for example journalctl -u app -n 500. The output is shown on the service page.' },
    ],
  },
  {
    id: 'sleep',
    title: 'Idle policy',
    fields: [
      { key: 'idle_timeout_s', tier: 'tuning', label: 'Idle timeout', kind: 'duration', nullable: true, driverOnly: true, empty: 'Disabled', hint: 'Time without requests before the service is stopped. Leave empty to disable.' },
      { key: 'idle_command', tier: 'exec', label: 'Idle command', kind: 'argv', nullable: true, unset: true, driverOnly: true, empty: 'None', hint: 'Optional. Runs once before the idle timeout, for example to release GPU memory.' },
      { key: 'idle_command_after_s', tier: 'tuning', label: 'Idle command delay', kind: 'duration', nullable: true, unset: true, driverOnly: true, empty: 'Not set', hint: 'Time without requests before the idle command runs. Must be shorter than the idle timeout.' },
    ],
  },
  {
    id: 'ready',
    title: 'Readiness',
    fields: [
      { key: 'health_path', tier: 'tuning', label: 'Health path', nullable: true, mono: true, empty: 'Disabled', hint: 'Path that responds when the service is available. Leave empty to disable.' },
      {
        key: 'readiness', tier: 'routing', label: 'Readiness check', nullable: true, unset: true,
        options: {
          '': 'Automatic', http: 'HTTP response from the health path', tcp: 'TCP connection',
          command: 'Exit code 0 from the status command', none: 'Exit code 0 from the start command',
        },
        hint: 'Automatic uses the health path if set, otherwise a TCP connection.',
      },
      { key: 'start_timeout_s', tier: 'tuning', label: 'Start timeout', kind: 'duration', driverOnly: true, hint: 'Maximum time from the first request until the service is ready.' },
    ],
  },
]

/** Folded away: the defaults suit most services. */
export const advanced: Section = {
  id: 'advanced',
  title: 'Advanced',
  description: 'Timeouts, limits and exit codes',
  fields: [
    { key: 'timeouts.connect_s', tier: 'tuning', label: 'Connect timeout', kind: 'duration', hint: 'Maximum time to establish a connection to the upstream.' },
    { key: 'timeouts.read_s', tier: 'tuning', label: 'Read timeout', kind: 'duration', nullable: true, empty: 'Disabled', hint: 'Maximum time without data from the upstream. Leave empty to disable.' },
    { key: 'max_waiting', tier: 'tuning', label: 'Queue limit', kind: 'integer', driverOnly: true, hint: 'Maximum number of requests waiting for the service to start. Further requests are rejected.' },
    { key: 'command_timeout_s', tier: 'tuning', label: 'Command timeout', kind: 'duration', driverOnly: true, hint: 'Maximum duration of a command before it is terminated.' },
    { key: 'stop_confirm_s', tier: 'tuning', label: 'Stop confirmation timeout', kind: 'duration', driverOnly: true, hint: 'Maximum time to confirm that the service has stopped.' },
    { key: 'health_ok_status', tier: 'tuning', label: 'Healthy status codes', kind: 'codes', nullable: true, unset: true, empty: 'Any 2xx', hint: 'HTTP status codes that indicate readiness, for example 200, 401.' },
    { key: 'stopped_exit_codes', tier: 'tuning', label: 'Stopped exit codes', kind: 'codes', driverOnly: true, drivers: ['command', 'http'], hint: 'Status command exit codes that indicate that the service is stopped.' },
    { key: 'env', tier: 'exec', label: 'Environment variables', kind: 'env', driverOnly: true, tunnelToo: true, empty: 'None', hint: 'Names of the variables passed to commands, for example HOMELAB_TOKEN. Values are read from the gateway environment.' },
    { key: 'ssh_agent', tier: 'exec', label: 'SSH agent access', driverOnly: true, tunnelToo: true, options: { false: 'Disabled', true: 'Enabled' }, hint: 'Allows commands to use the SSH agent of the gateway.' },
  ],
}

const fields = [...sections, advanced].flatMap(section => section.fields)

export const findField = (key: string) => fields.find(field => field.key === key)!

/** True if `key` (`timeouts.read_s`) is a form field. */
export const isFieldKey = (key: string) => fields.some(field => field.key === key)

/** The field's edit tier: the server's per-key tier, else its own. */
export const fieldTier = (field: Field, tiers: ConfigView['tiers']): Tier => {
  const key = field.key.split('.')[0]
  return (Object.hasOwn(tiers, key) ? tiers[key] : undefined) ?? field.tier
}

/** A driver-only field that doesn't apply under `driver`. `env` and `ssh_agent` still do on a service with a
 * tunnel or a log command. */
export const needsDriver = (field: Field, driver: string, definition: Definition) =>
  !!field.driverOnly && (driver === 'none'
    ? !(field.tunnelToo && (definition.tunnel != null || definition.logs != null))
    : field.drivers != null && !field.drivers.includes(driver))

/** Edits to fields that don't apply under `driver` go with the choice of it. */
export function dropDriverEdits(edits: Values, definition: Definition, driver: string) {
  for (const field of fields) {
    if (needsDriver(field, driver, definition)) delete edits[field.key]
  }
}

/** Driver settings only hestia.yml can hold, with the drivers that use them. */
const fileOnly: Record<string, string[]> = {
  start_request: ['http'], stop_request: ['http'], wake_on_lan: ['command', 'docker', 'http'],
  arguments: ['command', 'process'],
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

const read = (definition: Definition, key: string): unknown => {
  const [parent, child] = key.split('.')
  return child ? asDefinition(definition[parent])?.[child] : definition[parent]
}

/** The field's text: what the definition sets, else what applies without it (`defaults`, from the server). */
export function fieldValue(definition: Definition, field: Field, defaults: Definition): string {
  const own = read(definition, field.key)
  // Null is a choice of its own (never stop), unlike a missing key.
  const raw = own === undefined ? read(defaults, field.key) : own
  if (raw === undefined) return ''
  if (raw === null && field.nullable) return ''
  if (field.key === 'health_path' && raw === '') return '/'
  // A hand-written file can hold anything: what doesn't fit the field's format is shown as JSON.
  if (Array.isArray(raw)) {
    if (field.kind === 'argv' && raw.every(item => typeof item === 'string')) return formatArgv(raw)
    if (field.kind === 'codes' || field.kind === 'env' || field.kind === 'nodes') return raw.join(', ')
  }
  return typeof raw === 'string' ? raw : JSON.stringify(raw)
}

/** True if `value` differs from what Hestia uses when the key is left out. */
export const isSet = (field: Field, value: string, defaults: Definition) => value !== fieldValue({}, field, defaults)

const formKeys = new Set(['id', ...fields.map(field => field.key.split('.')[0])])

/** What the definition sets that the form has no control for (`tunnel`, `tls_ca`, ...). */
export const notInForm = (definition: Definition) =>
  Object.keys(definition).filter(key => !formKeys.has(key) && definition[key] != null)

/** The lifecycle the settings amount to, in a sentence or two; null for a service managed elsewhere. */
export function describeService(value: (field: Field) => string, driver: string): string | null {
  if (driver === 'none') return null
  const get = (key: string) => value(findField(key))
  const start = spokenSeconds(get('start_timeout_s'))
  const stop = spokenSeconds(get('idle_timeout_s'))
  const idle = get('idle_command').trim() ? spokenSeconds(get('idle_command_after_s')) : null
  const starts = `The service starts on request${start ? `, with a timeout of ${start}` : ''}.`
  const step = idle && `The idle command runs after ${idle} without requests`
  if (get('idle_timeout_s').trim() === '') return `${starts} ${step ? step + '. ' : ''}Automatic stop is disabled.`
  if (!stop) return starts
  return `${starts} ${step ? `${step}, and the service stops after ${stop}` : `It stops after ${stop} without requests`}.`
}

/** Items separated by commas or spaces; brackets and quotes from a pasted list are ignored. */
const listItems = (value: string) => value.replace(/^\s*\[|\]\s*$|["']/g, '').split(/[\s,]+/).filter(Boolean)

function parseValue(field: Field, value: string): unknown {
  if (field.nullable && value === '') return null
  switch (field.kind) {
    case 'duration':
    case 'integer': {
      const number = Number(value)
      if (!value.trim() || !Number.isFinite(number) || (field.kind === 'integer' && !Number.isSafeInteger(number))) {
        throw new Error(field.kind === 'integer' ? 'Enter a whole number.' : 'Enter a number.')
      }
      return number
    }
    case 'argv': {
      const argv = parseArgv(value)
      if (!argv.length) throw new Error('Enter a command.')
      if (argv.includes('')) throw new Error('Empty arguments are not allowed.')
      return argv
    }
    case 'codes': {
      const codes = listItems(value).map(Number)
      if (!codes.length || !codes.every(Number.isSafeInteger)) throw new Error('Enter whole numbers, separated by commas.')
      return codes
    }
    case 'env': {
      const names = listItems(value)
      if (!names.every(name => /^[A-Za-z_][A-Za-z0-9_]*$/.test(name))) {
        throw new Error('Enter variable names only, without values.')
      }
      return names
    }
    case 'nodes': {
      const names = listItems(value)
      if (!names.every(name => /^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(name))) {
        throw new Error('Enter machine names of letters, digits, dots, hyphens and underscores.')
      }
      return names
    }
    default:
      return field.options?.true ? value === 'true' : value
  }
}

/** The definition to write: `base` with `edits` applied. Edits to fields `allowed` rejects (locked since they
 * were made, e.g. the edit level went down) are left out, not sent to fail. */
export function buildDefinition(base: Definition, edits: Values, allowed: (field: Field) => boolean = () => true) {
  const body = { ...base }
  const errors: Values = {}
  const driver = edits.driver ?? base.driver ?? 'none'
  const changing = edits.driver !== undefined
  for (const [key, drivers] of Object.entries(fileOnly)) {
    if (changing && !drivers.includes(driver)) delete body[key]
  }
  for (const field of fields) {
    const [key, child] = field.key.split('.')
    if (needsDriver(field, driver, base) && changing) {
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
