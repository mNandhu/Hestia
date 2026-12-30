import { existsSync } from 'node:fs'
import { expect, test } from './fixtures'

// The "starting up" page (P5.5): a browser opening a sleeping service's page sees it wake, then lands in the app.
test('Opening a sleeping service in the browser shows it waking, then the app', async ({ page, hestia }) => {
  expect(existsSync(hestia.marker)).toBe(false)
  const first = await page.goto(hestia.proxyUrl + '/services/sleeper/')
  expect(first?.status()).toBe(503)
  await expect(page.getByRole('heading', { name: 'Waking sleeper' })).toBeVisible()
  // The start takes 1.5 s; then the page reloads into the upstream's own answer.
  await expect(page.locator('body')).toHaveText('ok', { timeout: 15_000 })
  expect(existsSync(hestia.marker)).toBe(true)
})

test("A start that fails says so, by kind and exit code", async ({ page, hestia }) => {
  await page.goto(hestia.proxyUrl + '/services/broken/')
  await expect(page.getByRole('heading', { name: "broken didn't start" })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('Its start command failed (exit code 1).')).toBeVisible()
})

test('A service with several nodes asks for one, and starts there', async ({ page, hestia, request }) => {
  await page.goto(hestia.proxyUrl + '/services/roamer/')
  await expect(page.getByRole('heading', { name: 'Select a node for roamer' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'alpha last used' })).toBeVisible()
  await page.waitForTimeout(1500) // it waits for the choice
  const status = () => request.get(hestia.proxyUrl + '/_hestia/status/roamer').then(r => r.json())
  expect((await status()).state).toBe('cold')

  await page.getByRole('button', { name: 'beta' }).click()
  await expect(page.getByText('Starting on beta')).toBeVisible()
  await expect(page.locator('body')).toHaveText('ok', { timeout: 15_000 })
  expect((await status()).node).toBe('beta')
})

test('A start can be stopped, and the page asks for the options again', async ({ page, hestia, request }) => {
  const api = (path: string, options = {}) =>
    request.fetch(hestia.adminUrl + '/api/v1/services/tunable' + path, { headers: { Authorization: `Bearer ${hestia.apiKey}` }, ...options })
  await page.goto(hestia.proxyUrl + '/services/tunable/')
  await expect(page.getByRole('heading', { name: 'Select options for tunable' })).toBeVisible()
  await page.getByLabel('Speed').selectOption('slow')
  await page.getByRole('button', { name: 'Start' }).click()
  await expect(page.getByRole('heading', { name: 'Waking tunable' })).toBeVisible()
  await expect.poll(async () => (await (await api('')).json()).state).toBe('starting')

  expect((await (await api('/stop', { method: 'POST' })).json()).ok).toBe(true)
  await expect(page.getByRole('heading', { name: 'Select options for tunable' })).toBeVisible()
  await expect(page.getByLabel('Speed')).toHaveValue('slow')
  await page.getByLabel('Speed').selectOption('fast')
  await page.getByRole('button', { name: 'Start' }).click()
  await expect(page.locator('body')).toHaveText('ok', { timeout: 15_000 })
})

test('The page can cancel the start it is showing', async ({ page, hestia, request }) => {
  await page.goto(hestia.proxyUrl + '/services/tunable/')
  await page.getByLabel('Speed').selectOption('slow')
  await page.getByRole('button', { name: 'Start' }).click()
  await page.getByRole('button', { name: 'Cancel start' }).click()
  await expect(page.getByRole('heading', { name: 'Select options for tunable' })).toBeVisible()
  const status = await request.get(hestia.proxyUrl + '/_hestia/status/tunable').then(r => r.json())
  expect(status).toMatchObject({ state: 'cold', cancelled: true })
})

test('The page lists what the choose command offers, and starts with the pick', async ({ page, hestia, request }) => {
  await page.goto(hestia.proxyUrl + '/services/picky/')
  await expect(page.getByRole('heading', { name: 'Select an option for picky' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'beta, GPU 1 Best match 21.4 GB free' })).toBeVisible()
  await expect(page.getByLabel('GPU')).toBeHidden()
  await page.getByText('Other options').click()
  await expect(page.getByLabel('GPU')).toBeVisible()
  await page.getByRole('button', { name: /alpha, GPU 0/ }).click()
  await expect(page.getByText('Starting with alpha, GPU 0')).toBeVisible()
  await expect(page.locator('body')).toHaveText('ok', { timeout: 15_000 })
  const status = await request.get(hestia.proxyUrl + '/_hestia/status/picky').then(r => r.json())
  expect(status).toMatchObject({ state: 'ready', node: 'alpha' })
})
