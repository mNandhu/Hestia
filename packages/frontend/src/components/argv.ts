/**
 * Commands as the form shows them: one line, quoted the way a shell would, for the argv list hestia.yml holds.
 * Only quoting is understood. Hestia runs commands without a shell, so `$HOME`, `*`, `|` and `~` stay as written.
 */

const plain = /^[A-Za-z0-9_@%+=:,./~-]+$/

const quote = (arg: string) =>
  plain.test(arg) ? arg
    : !/["\\$`]/.test(arg) ? `"${arg}"`
      : `'${arg.replaceAll("'", `'\\''`)}'`

export const formatArgv = (argv: string[]) => argv.map(quote).join(' ')

/** The argument list in `text`. A pasted JSON list of strings (the old form, or from hestia.yml) works too. */
export function parseArgv(text: string): string[] {
  const json = jsonList(text)
  if (json) {
    if (!json.every(item => typeof item === 'string')) throw new Error('Each argument must be a quoted string.')
    return json
  }
  const argv: string[] = []
  let word: string | null = null // null between words; '' is a started, still empty one
  let i = 0
  while (i < text.length) {
    const c = text[i]
    if (/\s/.test(c)) {
      if (word !== null) argv.push(word)
      word = null
      i += 1
    } else if (c === "'") {
      const end = text.indexOf("'", i + 1)
      if (end < 0) throw new Error("Unclosed ' quote.")
      word = (word ?? '') + text.slice(i + 1, end)
      i = end + 1
    } else if (c === '"') {
      word ??= ''
      i += 1
      while (i < text.length && text[i] !== '"') {
        // Inside double quotes a backslash only escapes these, as in a shell.
        if (text[i] === '\\' && i + 1 < text.length && '"\\$`'.includes(text[i + 1])) i += 1
        word += text[i]
        i += 1
      }
      if (i >= text.length) throw new Error('Unclosed " quote.')
      i += 1
    } else if (c === '\\') {
      if (i + 1 >= text.length) throw new Error('Trailing backslash.')
      // A backslash at the end of a line continues it.
      if (text[i + 1] !== '\n') word = (word ?? '') + text[i + 1]
      i += 2
    } else {
      word = (word ?? '') + c
      i += 1
    }
  }
  if (word !== null) argv.push(word)
  return argv
}

function jsonList(text: string): unknown[] | null {
  if (!text.trimStart().startsWith('[')) return null
  try {
    const list: unknown = JSON.parse(text)
    return Array.isArray(list) ? list : null
  } catch {
    return null
  }
}
