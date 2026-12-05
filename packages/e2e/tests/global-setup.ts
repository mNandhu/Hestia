import { execFileSync } from 'node:child_process'
import { readdirSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { HOME_PREFIX, OWNER, backend } from './harness'

const alive = (pid: number) => {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM'
  }
}

/** Sync the backend venv once, before any worker starts a server from it, and remove test homes left by
 * workers that were killed outright (their servers died with them: see `serveCommand`). */
export default function globalSetup() {
  for (const name of readdirSync(tmpdir())) {
    if (!name.startsWith(HOME_PREFIX)) continue
    const home = join(tmpdir(), name)
    let owner = NaN
    try {
      owner = Number(readFileSync(join(home, OWNER), 'utf8'))
    } catch {
      continue // not ours, or still being set up
    }
    if (Number.isSafeInteger(owner) && owner > 0 && !alive(owner)) rmSync(home, { recursive: true, force: true })
  }
  execFileSync('uv', ['sync', '--locked', '--quiet', '--project', backend], { stdio: 'inherit' })
}
