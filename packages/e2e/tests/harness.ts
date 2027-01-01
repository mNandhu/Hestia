import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { randomBytes } from 'node:crypto'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type Server, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'

const host = '127.0.0.1'
export const HOME_PREFIX = 'hestia-e2e-'
export const OWNER = 'owner.pid'
export const backend = fileURLToPath(new URL('../../backend/', import.meta.url))
export const productionBuild = join(backend, 'src/hestia/web')
/** With React's development build, which reports mistakes such as duplicate keys to the console. */
export const developmentBuild = fileURLToPath(new URL('../.web-dev/', import.meta.url))
// The venv's own entry point, synced once by global-setup.ts: no `uv run` per test (it may sync, racing other
// workers) and no uv → python grandchild between the harness and the server.
const hestiaBin = join(backend, '.venv/bin/hestia')
// Only what the server needs from the developer's environment: no HESTIA_*, no proxies, no virtualenv.
const passEnv = ['PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'TZ']

function listen(server: Server): Promise<string> {
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, host, () => {
      server.off('error', reject)
      resolve(`http://${host}:${(server.address() as AddressInfo).port}`)
    })
  })
}

function commandService(marker: string, start: string) {
  // Quote argv items for YAML, using the spacing of Hestia's round-trip writer.
  const argv = (...args: string[]) => `[${args.map(arg => JSON.stringify(arg)).join(', ')}]`
  return `    driver: command
    readiness: command
    start: ${argv('sh', '-c', start, 'sh', marker)}
    stop: ${argv('rm', '-f', marker)}
    status: ${argv('test', '-e', marker)}
    stopped_exit_codes: [1]`
}

/** `hestia serve` dies with this worker even if it's killed outright (no `finally` runs): on Linux the server
 * gets SIGKILL when its parent goes (setpriv's parent-death signal). */
function serveCommand(): [string, string[]] {
  if (process.platform === 'linux' && existsSync('/usr/bin/setpriv')) return ['/usr/bin/setpriv', ['--pdeathsig', 'SIGKILL', '--', hestiaBin, 'serve']]
  return [hestiaBin, ['serve']]
}

class LaunchError extends Error {
  readonly bindConflict: boolean

  constructor(cause: unknown, log: string) {
    super(`Could not start Hestia: ${String(cause)}\n${log}`, { cause })
    this.bindConflict = (cause as NodeJS.ErrnoException | undefined)?.code === 'EADDRINUSE' ||
      /uvicorn\.error: \[errno \d+\] error while attempting to bind on address [^\n]+: (?:\[errno \d+\] )?address already in use$/im.test(log)
  }
}

async function launch(webDir: string, home: string, apiKey: string, proxyPort: string, adminPort: string) {
  const env = Object.fromEntries(passEnv.flatMap(name => (process.env[name] === undefined ? [] : [[name, process.env[name]]])))
  const [command, args] = serveCommand()
  const child = spawn(command, args, {
    cwd: home,
    detached: true,
    stdio: ['ignore', 'ignore', 'pipe'],
    env: {
      ...env,
      HESTIA_HOME: home,
      HESTIA_API_KEY: apiKey,
      HESTIA_HOST: host,
      HESTIA_PORT: proxyPort,
      HESTIA_ADMIN_PORT: adminPort,
      HESTIA_WEB_DIR: webDir,
    },
  })
  const exited = new Promise<void>(resolve => child.once('close', () => resolve()))
  const lines = createInterface({ input: child.stderr })
  let log = ''
  async function stop() {
    const pid = child.pid
    if (!pid || child.exitCode !== null || child.signalCode !== null) return exited
    const signalGroup = (signal: NodeJS.Signals) => {
      try {
        process.kill(-pid, signal)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ESRCH') throw error
      }
    }
    signalGroup('SIGTERM')
    const force = setTimeout(() => signalGroup('SIGKILL'), 5000)
    try {
      await exited
    } finally {
      clearTimeout(force)
    }
  }

  const ready = Promise.withResolvers<string[]>()
  const timeout = setTimeout(() => ready.reject(new Error('Timed out waiting for Hestia to listen')), 60_000)
  child.once('error', ready.reject)
  void exited.then(() => ready.reject(new Error('Hestia exited during startup')))
  // With port 0 uvicorn reports each bound address. Hestia starts the proxy first.
  const bound: string[] = []
  lines.on('line', line => {
    log += line + '\n'
    const url = line.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/)?.[1]
    if (url) bound.push(url)
    if (bound.length === 2) ready.resolve(bound)
  })
  try {
    const [proxyUrl, adminUrl] = await ready.promise
    return { proxyUrl, adminUrl, stop, log: () => log }
  } catch (error) {
    await stop()
    throw new LaunchError(error, log)
  } finally {
    clearTimeout(timeout)
  }
}

export async function createHarness(webDir: string) {
  const hold = new Set<ServerResponse>()
  const upstream = createServer((request, response) => {
    if (request.url === '/hold') {
      hold.add(response)
      response.once('close', () => hold.delete(response))
      response.write('held\n')
    } else {
      response.end('ok')
    }
  })
  const release = () => {
    for (const response of hold) response.end('released\n')
    hold.clear()
  }
  const home = await mkdtemp(join(tmpdir(), HOME_PREFIX))
  await writeFile(join(home, OWNER), String(process.pid)) // global-setup reaps it if this worker is killed
  const configPath = join(home, 'hestia.yml')
  const marker = join(home, 'sleeper.up')
  const apiKey = randomBytes(32).toString('hex')
  let server: Awaited<ReturnType<typeof launch>> | undefined
  const logs: string[] = []

  async function dispose() {
    release()
    try {
      await server?.stop()
    } finally {
      const closed = new Promise<void>(resolve => upstream.close(() => resolve()))
      upstream.closeAllConnections()
      await closed
      await rm(home, { recursive: true, force: true })
    }
  }

  try {
    const upstreamUrl = await listen(upstream)
    await writeFile(configPath, `# Registry used by the dashboard tests
services:
  sleeper:
    upstream: ${upstreamUrl}
${commandService(marker, 'sleep 1.5; touch "$1"')}
    logs: [seq, -f, 'line %g', '1', '400']
    idle_timeout_s: 300  # Keep awake while the dashboard is under test
  broken:
    upstream: ${upstreamUrl}
${commandService(join(home, 'broken.up'), 'exit 1')}
  passthrough:
    upstream: ${upstreamUrl}
    driver: none
  roamer:
    upstream: ${upstreamUrl}
    driver: command
    readiness: command
    nodes: [alpha, beta, gamma]
    ask_node: true
    start: [sh, -c, 'sleep 0.7; touch "$1"', sh, '${join(home, 'roamer.{node}')}']
    stop: [rm, -f, '${join(home, 'roamer.{node}')}']
    status: [test, -e, '${join(home, 'roamer.{node}')}']
    stopped_exit_codes: [1]
  tunable:
    upstream: ${upstreamUrl}
    driver: command
    readiness: command
    arguments:
      speed: {label: Speed, choices: [fast, slow], ask: true}
    start: [sh, -c, '[ "$2" = fast ] || sleep 60; touch "$1"', sh, '${join(home, 'tunable.up')}', '{speed}']
    stop: [rm, -f, '${join(home, 'tunable.up')}']
    status: [test, -e, '${join(home, 'tunable.up')}']
    stopped_exit_codes: [1]
  picky:
    upstream: ${upstreamUrl}
    driver: command
    readiness: command
    nodes: [alpha, beta]
    ask_node: true
    arguments:
      gpu: {label: GPU, choices: [0, 1]}
    choose: [cat, '${join(home, 'picky.options')}']
    start: [sh, -c, 'sleep 0.7; touch "$1"', sh, '${join(home, 'picky.{node}')}', '{gpu}']
    stop: [rm, -f, '${join(home, 'picky.{node}')}']
    status: [test, -e, '${join(home, 'picky.{node}')}']
    stopped_exit_codes: [1]
  # Every option that puts something on the service page, together. A new one goes here too.
  everything:
    upstream: ${upstreamUrl}
    health_path: /health
    tunnel: [sleep, infinity]
    driver: command
    readiness: command
    nodes: [alpha, beta]
    ask_node: true
    arguments:
      gpu: {label: GPU, choices: [0, 1], ask: true}
      model: {label: Model, default: small}
    choose: [cat, '${join(home, 'everything.options')}']
    start: [sh, -c, 'sleep 0.7; touch "$1"', sh, '${join(home, 'everything.{node}')}', '{gpu}', '{model}']
    stop: [rm, -f, '${join(home, 'everything.{node}')}']
    status: [test, -e, '${join(home, 'everything.{node}')}']
    stopped_exit_codes: [1]
    logs: [seq, -f, 'line %g', '1', '400']
    idle_timeout_s: 300
    idle_command: ['true']
    idle_command_after_s: 200
    max_waiting: 5
`)
    await writeFile(join(home, 'everything.options'), 'node=beta\ngpu=1\nreason=21.4 GB free\n\nnode=alpha\ngpu=0\nreason=9.8 GB free\n\nreason=gamma did not answer\n')
    await writeFile(join(home, 'picky.options'), 'node=beta\ngpu=1\nreason=21.4 GB free\n\nnode=alpha\ngpu=0\nreason=9.8 GB free\n')
    let current = await launch(webDir, home, apiKey, '0', '0')
    server = current
    const { adminUrl, proxyUrl } = current
    return {
      adminUrl,
      proxyUrl,
      apiKey,
      configPath,
      marker,
      release,
      stop: () => current.stop(),
      restart: async () => {
        // Same ports, so the page reconnects; once more if another socket took one meanwhile.
        const launchOnSamePorts = () => launch(webDir, home, apiKey, new URL(proxyUrl).port, new URL(adminUrl).port)
        let firstFailure: LaunchError | undefined
        const next = await launchOnSamePorts().catch(async first => {
          if (!(first instanceof LaunchError) || !first.bindConflict) throw first
          firstFailure = first
          try {
            return await launchOnSamePorts()
          } catch (second) {
            throw new AggregateError([first, second], `Hestia restart failed twice.\n${first.message}\n${String(second)}`)
          }
        })
        logs.push(current.log())
        if (firstFailure) logs.push(firstFailure.message)
        current = server = next
      },
      log: () => [...logs, current.log()].join('\n'),
      dispose,
    }
  } catch (error) {
    await dispose()
    throw error
  }
}
