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
