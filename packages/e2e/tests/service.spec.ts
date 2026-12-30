import { writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { expect, test } from './fixtures'

test('copies the proxy URL for an unmanaged service', async ({ page, context, hestia, signIn }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await signIn('/services/passthrough')

  await expect(page.getByText('Not managed', { exact: true })).toBeVisible()
  await expect(page.getByText('Proxied only', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Starts and stops' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Copy URL' }).click()
  await expect(page.getByText('Service URL copied', { exact: true })).toBeVisible()
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe(`${hestia.proxyUrl}/services/passthrough`)
})

test('the service page starts its service with the s shortcut', async ({ page, signIn }) => {
  await signIn('/services/sleeper')
  await expect(page.getByRole('button', { name: 'Start', exact: true })).toBeEnabled()
  await page.keyboard.press('s')
  await expect(page.getByText('Awake', { exact: true })).toBeVisible()
})

test('Esc in the search box clears it without leaving the service page', async ({ page, signIn }) => {
  await signIn('/services/sleeper')
  const search = page.getByRole('textbox', { name: 'Search services' })
  await page.keyboard.press('/')
  await expect(search).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(search).not.toBeFocused()
  await expect(page).toHaveURL(/\/services\/sleeper$/)
  await page.keyboard.press('Escape') // from the page itself: back to the list
  await expect(page).toHaveURL(/\/services$/)
})

test('an unavailable action stays focusable and does nothing; the running one keeps focus', async ({ page, signIn }) => {
  await signIn('/services/sleeper')
  const stop = page.getByRole('button', { name: 'Stop', exact: true })
  await expect(stop).toHaveAttribute('aria-disabled', 'true') // asleep: nothing to stop
  let posts = 0
  page.on('request', request => { if (request.method() === 'POST') posts++ })
  await stop.click({ force: true })
  expect(posts).toBe(0)

  const start = page.getByRole('button', { name: 'Start', exact: true })
  await start.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Awake', { exact: true })).toBeVisible()
  await expect(start).toBeFocused()
})

test('an unknown service has a not-found state', async ({ page, signIn }) => {
  await signIn('/services/unknown')
  await expect(page.getByRole('heading', { name: 'No service called “unknown”' })).toBeVisible()
})

test('a service that is kept off refuses requests until it is resumed', async ({ page, hestia, request, signIn }) => {
  await signIn('/services/sleeper')
  await page.getByRole('button', { name: 'Keep off', exact: true }).click()
  await expect(page.getByText('Kept off', { exact: true })).toBeVisible()
  const refused = await request.get(`${hestia.proxyUrl}/services/sleeper/`)
  expect(refused.status()).toBe(503)
  expect((await refused.json()).kind).toBe('held')

  await page.getByRole('button', { name: 'Resume', exact: true }).click()
  await expect(page.getByText('Asleep', { exact: true })).toBeVisible()
  expect((await request.get(`${hestia.proxyUrl}/services/sleeper/`)).status()).toBe(200)
  await expect(page.getByText('Awake', { exact: true })).toBeVisible()
})

test('shows the log of a sleeping service without waking it, and holds still while scrolled up', async ({ page, signIn }) => {
  await signIn('/services/passthrough')
  await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Logs' })).toHaveCount(0) // no `logs` command

  let reads = 0
  page.on('request', request => { if (request.url().endsWith('/sleeper/logs')) reads++ })
  await page.goto('/services/sleeper')
  await expect(page.getByRole('button', { name: 'Show logs' })).toBeVisible()
  expect(reads).toBe(0)
  await page.getByRole('button', { name: 'Show logs' }).click()
  const log = page.getByLabel('Log of sleeper')
  await expect(log).toContainText('line 400')
  await expect.poll(() => log.evaluate(e => e.scrollHeight - e.scrollTop - e.clientHeight)).toBeLessThan(2)
  await expect(page.getByText(/Refreshes in [1-5] s/)).toBeVisible()

  await log.evaluate(e => { e.scrollTop = 0 })
  await expect(page.getByText('Paused while scrolled up')).toBeVisible()
  await page.getByRole('button', { name: 'Go to latest' }).click()
  await expect(page.getByText(/Refreshes in [1-5] s/)).toBeVisible()
  await expect.poll(() => reads, { timeout: 10_000 }).toBeGreaterThan(1)
  await expect(page.getByText('Asleep', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Hide logs' }).click()
  await expect(log).toHaveCount(0)
})

test('a node is chosen before the start, and a running service moves with a restart', async ({ page, signIn }) => {
  await signIn('/services/roamer')
  const node = page.getByLabel('Node', { exact: true })
  await expect(node).toHaveValue('alpha')
  await node.selectOption('gamma')
  await expect(page.getByText('roamer starts on gamma from now on')).toBeVisible()
  await expect(node).toHaveValue('gamma')
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Awake', { exact: true })).toBeVisible()

  await node.selectOption('beta')
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(node).toHaveValue('gamma')
  await node.selectOption('beta')
  await page.getByRole('button', { name: 'Restart', exact: true }).last().click()
  await expect(page.getByText(/roamer restarted on beta/)).toBeVisible({ timeout: 15_000 })
  await expect(node).toHaveValue('beta')
})

test('an argument is chosen before a start, a start can be stopped, and changing one mid-start begins it again', async ({ page, signIn }) => {
  await signIn('/services/tunable')
  const speed = page.getByLabel('Speed')
  const stop = page.getByRole('button', { name: 'Stop', exact: true })
  await expect(speed).toHaveValue('fast')
  await speed.selectOption('slow')
  await expect(page.getByText('tunable starts with Speed slow from now on')).toBeVisible()

  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Waking', { exact: true })).toBeVisible()
  await stop.click()
  await expect(page.getByText('Asleep', { exact: true })).toBeVisible()
  await expect(page.getByText('Start cancelled')).toBeVisible()

  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Waking', { exact: true })).toBeVisible()
  await speed.selectOption('fast')
  await expect(page.getByText('It is starting with slow.')).toBeVisible()
  await page.getByRole('button', { name: 'Restart', exact: true }).last().click()
  await expect(page.getByText('Awake', { exact: true })).toBeVisible({ timeout: 15_000 })
  await expect(speed).toHaveValue('fast')
})

test('the choose command decides until an option is pinned, and its failure is shown', async ({ page, hestia, signIn }) => {
  await signIn('/services/picky')
  await expect(page.getByText('Automatic. Last: alpha, GPU 0')).toBeVisible()
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Automatic: beta, GPU 1. 21.4 GB free')).toBeVisible()
  await expect(page.getByText(/took .*\. beta, GPU 1: 21\.4 GB free/)).toBeVisible()

  await page.getByRole('button', { name: 'Show options' }).click()
  await page.getByRole('button', { name: 'Pin alpha, GPU 0' }).click()
  await expect(page.getByText('It is running on beta, GPU 1.')).toBeVisible()
  await page.getByRole('button', { name: 'Restart', exact: true }).last().click()
  await expect(page.getByText('Pinned: alpha, GPU 0')).toBeVisible({ timeout: 15_000 })

  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByText('Asleep', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Select', exact: true }).click()
  await expect(page.getByText('picky selects its options automatically from the next start')).toBeVisible()
  await writeFile(join(dirname(hestia.configPath), 'picky.options'), 'nonsense')
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Last start failed: choose_failed')).toBeVisible()
  await expect(page.getByLabel('Output of the selection command')).toHaveText('nonsense')
})
