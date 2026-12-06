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

test('the theme follows the system until day or night is picked on the login page', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.goto('/login')
  const html = page.locator('html')
  const theme = page.getByRole('group', { name: 'Theme' })
  await expect(theme.getByRole('button', { name: 'System' })).toHaveAttribute('aria-pressed', 'true')
  await expect(html).toHaveAttribute('data-theme', 'night')
  await page.emulateMedia({ colorScheme: 'light' })
  await expect(html).not.toHaveAttribute('data-theme')

  await theme.getByRole('button', { name: 'Night' }).click()
  await expect(html).toHaveAttribute('data-theme', 'night')
  await page.reload()
  await expect(html).toHaveAttribute('data-theme', 'night')
  await expect(theme.getByRole('button', { name: 'Night' })).toHaveAttribute('aria-pressed', 'true')

  await theme.getByRole('button', { name: 'System' }).click()
  await expect(html).not.toHaveAttribute('data-theme')
})

test('the top bar theme menu picks system, day or night', async ({ page, signIn }) => {
  await page.emulateMedia({ colorScheme: 'light' })
  await signIn()
  const html = page.locator('html')
  const button = page.getByRole('button', { name: 'Theme' })
  await button.click()
  const menu = page.getByRole('menu', { name: 'Theme' })
  await expect(menu.getByRole('menuitemradio', { name: 'System' })).toHaveAttribute('aria-checked', 'true')
  await expect(menu.getByRole('menuitemradio', { name: 'System' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(menu).toBeHidden()
  await expect(html).toHaveAttribute('data-theme', 'night')
  await expect(button).toBeFocused()

  await button.click()
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await button.click()
  await expect(menu).toBeVisible()
  await page.getByRole('heading', { name: 'Services' }).click()
  await expect(menu).toBeHidden()
  await expect(html).toHaveAttribute('data-theme', 'night')
})
