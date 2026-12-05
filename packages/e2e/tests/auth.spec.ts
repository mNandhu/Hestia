import { expect, submitKey, test } from './fixtures'

test('sign-in returns to the requested service and keeps the key out of the browser', async ({ page, context, hestia }) => {
  await page.goto('/services/sleeper')
  await expect(page).toHaveURL(/\/login\?next=/)
  expect(new URL(page.url()).searchParams.get('next')).toBe('/services/sleeper')

  await submitKey(page, 'wrong key')
  await expect(page.getByRole('alert')).toContainText("That key isn't right.")
  await submitKey(page, hestia.apiKey)
  await expect(page).toHaveURL(/\/services\/sleeper$/)
  await expect(page.getByRole('heading', { name: 'sleeper' })).toBeVisible()
  expect(await page.evaluate(key => [localStorage, sessionStorage].map(storage =>
    JSON.stringify(Object.entries(storage)).includes(key),
  ), hestia.apiKey)).toEqual([false, false])
  expect(page.url()).not.toContain(hestia.apiKey)
  // The cookie is a signed session token, not the key, and scripts can't read it.
  const cookies = await context.cookies()
  expect(cookies.some(cookie => cookie.value.includes(hestia.apiKey))).toBe(false)
  expect(cookies.find(cookie => cookie.name.endsWith('hestia_session'))?.httpOnly).toBe(true)
  expect(await page.evaluate(async () => (await indexedDB.databases()).length)).toBe(0)

  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/login(?:\?|$)/)
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
})
