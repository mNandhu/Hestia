import { readFile } from 'node:fs/promises'
import { expect, test } from './fixtures'

const configPage = '/config/sleeper'
const configApi = '/api/v1/config'
const serviceApi = configApi + '/services/sleeper'

test('saving one field changes exactly one line and preserves YAML comments', async ({ page, signIn, hestia }) => {
  await signIn(configPage)
  const before = await readFile(hestia.configPath, 'utf8')
  const idle = page.getByLabel('Sleep after idle (s)', { exact: true })
  await expect(idle).toHaveValue('300')
  await idle.fill('450')
  await expect(idle).toHaveAccessibleDescription(/Edited/)
  await idle.fill('300')
  await expect(idle).not.toHaveAccessibleDescription(/Edited/)
  await idle.fill('450')
  const save = page.getByRole('button', { name: 'Save changes' })
  await expect(save).toBeInViewport()
  await save.click()
  await expect(page.getByText('Saved', { exact: true })).toBeVisible()
  await expect(idle).not.toHaveAccessibleDescription(/Edited/)

  expect(await readFile(hestia.configPath, 'utf8')).toBe(before.replace('idle_timeout_s: 300', 'idle_timeout_s: 450'))
})

test('explains why lifecycle fields are disabled for a proxy-only service', async ({ page, signIn }) => {
  await signIn('/config/passthrough')
  const idle = page.getByLabel('Sleep after idle (s)', { exact: true })
  await expect(idle).toBeDisabled()
  await expect(idle).toHaveAccessibleDescription(/Sleep and lifecycle limits require the command driver/)
  await page.getByLabel('Driver', { exact: true }).selectOption('command')
  await expect(idle).toBeEnabled()
  await expect(idle).not.toHaveAccessibleDescription(/require the command driver/)
})

test('a competing API write causes HTTP 412 and the changed-on-disk banner', async ({ page, signIn, hestia, request }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Sleep after idle (s)', { exact: true })
  await expect(idle).toHaveValue('300')
  await idle.fill('450')

  const headers = { Authorization: `Bearer ${hestia.apiKey}` }
  const current = await request.get(configApi, { headers })
  await expect(current).toBeOK()
  const { revision, services } = await current.json()

  // Hold the already-submitted UI write until the competing write reaches disk.
  await page.route(serviceApi, async route => {
    if (route.request().method() !== 'PUT') return route.fallback()
    try {
      const response = await request.put(serviceApi, {
        headers: { ...headers, 'If-Match': `"${revision}"` },
        data: { ...services.sleeper, idle_timeout_s: 600 },
      })
      await expect(response).toBeOK()
    } finally {
      await route.continue()
    }
  }, { times: 1 })

  const stale = page.waitForResponse(response =>
    new URL(response.url()).pathname === serviceApi && response.request().method() === 'PUT',
  )
  await page.getByRole('button', { name: 'Save changes' }).click()
  expect((await stale).status()).toBe(412)
  await expect(page.getByText('hestia.yml changed on disk.', { exact: true })).toBeVisible()
  await expect(idle).toHaveValue('450')
})

test('leaving a dirty config form asks whether to discard the edits', async ({ page, signIn }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Sleep after idle (s)', { exact: true })
  await idle.fill('450')
  const services = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Services' })
  const dialog = page.getByRole('dialog')

  await services.click()
  await expect(dialog).toContainText('Discard your changes to hestia.yml?')
  await dialog.getByRole('button', { name: 'Keep editing' }).click()
  await expect(page).toHaveURL(/\/config\/sleeper$/)
  await expect(idle).toHaveValue('450')

  await services.click()
  await dialog.getByRole('button', { name: 'Discard changes' }).click()
  await expect(page).toHaveURL(/\/services$/)
})
