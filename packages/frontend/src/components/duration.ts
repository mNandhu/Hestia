/** Durations are seconds in hestia.yml; the form shows a number and the unit that reads best. */
export const units = { s: 1, min: 60, h: 3600 } as const
export type Unit = keyof typeof units

/** The largest unit that gives a whole number: 1800 → 30 min, 90 → 90 s. Text that isn't a number stays as typed. */
export function splitSeconds(value: string): { text: string; unit: Unit } {
  const seconds = Number(value)
  if (!value.trim() || !Number.isFinite(seconds) || seconds <= 0) return { text: value, unit: 's' }
  const unit = seconds % 3600 === 0 ? 'h' : seconds % 60 === 0 ? 'min' : 's'
  return { text: unit === 's' ? value : String(seconds / units[unit]), unit }
}

/** The field's value in seconds; empty or invalid text goes through for the form's own checks. */
export function joinSeconds(text: string, unit: Unit): string {
  const number = Number(text)
  if (unit === 's' || !text.trim() || !Number.isFinite(number)) return text
  return String(Number((number * units[unit]).toFixed(3)))
}

const names = { s: 'second', min: 'minute', h: 'hour' }

/** "30 minutes", or null when it isn't a positive number of seconds. */
export function spokenSeconds(value: string): string | null {
  const { text, unit } = splitSeconds(value)
  const number = Number(text)
  return text.trim() && number > 0 && Number.isFinite(number) ? `${number} ${names[unit]}${number === 1 ? '' : 's'}` : null
}
