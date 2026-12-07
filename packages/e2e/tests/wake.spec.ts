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
  await expect(page.getByText('command_failed, exit 1.', { exact: false }).first()).toBeVisible()
})
