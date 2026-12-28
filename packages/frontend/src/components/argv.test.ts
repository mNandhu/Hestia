import { describe, expect, it } from 'vitest'
import { formatArgv, parseArgv } from './argv'

describe('commands as text', () => {
  it.each([
    [['systemctl', '--user', 'start', 'my-app']],
    [['ssh', '-o', 'BatchMode=yes', 'gpu-box', 'cd ~/ComfyUI && tmux new-session -d -s comfyui ./run.sh']],
    [['ssh', 'h', `case "$(docker inspect -f "{{.State.Running}}" x)" in true) exit 0;; esac`]],
    [['ssh', 'h', `touch '/srv/my file'`]],
    [['sh', '-c', `it's "$HOME" \\ \`x\``]],
    [['a', 'line\nbreak', 'tab\t', ' ', '', '[', '["x"]', '*', '#', 'é']],
    [['["x"]']],
    [['[1,']],
  ])('gives back the same list: %j', argv => {
    expect(parseArgv(formatArgv(argv))).toEqual(argv)
  })

  it('quotes only what needs it', () => {
    expect(formatArgv(['ssh', 'gpu-box', 'cd app && ./run.sh'])).toBe('ssh gpu-box "cd app && ./run.sh"')
  })

  it('reads quotes and backslashes like a shell, and expands nothing', () => {
    expect(parseArgv(`  a  'b c'"d \\"e\\" \\n"\\ f $HOME ~ | *\n`)).toEqual(['a', 'b cd "e" \\n f', '$HOME', '~', '|', '*'])
    expect(parseArgv('ssh \\\n  host')).toEqual(['ssh', 'host'])
  })

  it('takes a pasted JSON list', () => {
    expect(parseArgv(' ["ssh", "h", "a b"]')).toEqual(['ssh', 'h', 'a b'])
    expect(() => parseArgv('["sleep", 5]')).toThrow('Each argument must be a quoted string.')
  })

  it('says which quote is open', () => {
    expect(() => parseArgv(`ssh "a b`)).toThrow('Unclosed " quote.')
    expect(() => parseArgv(`ssh 'a b`)).toThrow("Unclosed ' quote.")
    expect(() => parseArgv('ssh \\')).toThrow('Trailing backslash.')
  })
})
