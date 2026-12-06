import { expect, serviceRow, submitKey, test } from './fixtures'

test('a failing session refetch keeps the app up', async ({ page, signIn, hestia }) => {
  await signIn()
  const failed = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/session' && r.status() === 500, { timeout: 30_000 })
  await page.route('**/api/v1/session', route => route.request().method() === 'GET' ? route.fulfill({ status: 500, body: 'boom' }) : route.fallback())
  // An HTTP error on the stream makes the dashboard re-check the session.
  const events = '**/api/v1/events'
  await page.route(events, route => route.fulfill({ status: 500, body: 'boom' }))
  await hestia.stop()
  await failed

  // Neither the login form nor the session-failure screen: the page is as it was, showing it is stale.
  await expect(page).toHaveURL(/\/services$/)
  await expect(page.getByRole('heading', { name: 'Services' })).toBeVisible()
  await expect(serviceRow(page, 'sleeper')).toBeVisible()
  await expect(page.getByText('Connection lost. Showing the last known state while Hestia reconnects.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in' })).toHaveCount(0)

  await page.unroute('**/api/v1/session')
  await page.unroute(events)
  await hestia.restart()
  await expect(page.getByRole('status').getByText('connected', { exact: true })).toBeVisible({ timeout: 30_000 })
})

test('an action that finishes after sign-out does not toast in the next session', async ({ page, signIn, hestia }) => {
  await signIn()
  const sleeper = serviceRow(page, 'sleeper')
  await sleeper.getByRole('button', { name: 'Start sleeper', exact: true }).click()
  await expect(sleeper.getByText('Waking', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/login(?:\?|$)/)

  await submitKey(page, hestia.apiKey)
  await expect(page).toHaveURL(hestia.adminUrl + '/services')
  // The start (1.5 s) finishes while the new session is up and its page shows the result.
  await expect(serviceRow(page, 'sleeper').getByText('Awake', { exact: true })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(/sleeper woke up/)).toHaveCount(0)
  await page.waitForTimeout(500)
  await expect(page.getByText(/sleeper woke up/)).toHaveCount(0)
})
