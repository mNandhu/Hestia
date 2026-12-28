import { readFile } from 'node:fs/promises'
import type { Page } from '@playwright/test'
import { expect, test } from './fixtures'

const configPage = '/config/sleeper'
const configApi = '/api/v1/config'
const serviceApi = configApi + '/services/sleeper'

test('saving one field changes exactly one line and preserves YAML comments', async ({ page, signIn, hestia }) => {
  await signIn(configPage)
  const before = await readFile(hestia.configPath, 'utf8')
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await expect(idle).toHaveValue('5')
  await idle.fill('7.5')
  await expect(idle).toHaveAccessibleDescription(/Edited/)
  await idle.fill('5')
  await expect(idle).not.toHaveAccessibleDescription(/Edited/)
  await idle.fill('7.5')
  const save = page.getByRole('button', { name: 'Save changes' })
  await expect(save).toBeInViewport()
  await save.click()
  await expect(page.getByText('Saved', { exact: true })).toBeVisible()
  await expect(idle).not.toHaveAccessibleDescription(/Edited/)

  expect(await readFile(hestia.configPath, 'utf8')).toBe(before.replace('idle_timeout_s: 300', 'idle_timeout_s: 450'))
})

test('shows lifecycle settings only for a service Hestia runs', async ({ page, signIn }) => {
  await signIn('/config/passthrough')
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await expect(page.getByRole('radio', { name: /Proxy only/ })).toBeChecked()
  await expect(idle).toHaveCount(0)
  await page.getByRole('radio', { name: /On demand/ }).check()
  await expect(idle).toHaveValue('15')
  await expect(page.getByText(/It stops after 15 minutes without requests/)).toBeVisible()
  await expect(page.getByLabel('Idle command delay', { exact: true })).toHaveCount(0)
  await page.getByLabel('Idle command', { exact: true }).fill('./free.sh')
  await expect(page.getByLabel('Idle command delay', { exact: true })).toBeVisible()
})

test('a command is edited as one line and saved as an argument list', async ({ page, signIn, hestia, request }) => {
  await signIn(configPage)
  const start = page.getByLabel('Start command', { exact: true })
  await expect(start).toHaveValue(/^sh -c /)
  await start.fill('ssh "gpu-box')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(start).toHaveAccessibleDescription(/Unclosed " quote/)
  await expect(start).toBeFocused()
  await start.fill('ssh gpu-box "cd app && ./run.sh"')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByText('Saved', { exact: true })).toBeVisible()
  await expect(start).toHaveValue('ssh gpu-box "cd app && ./run.sh"')
  const saved = await request.get(configApi, { headers: { Authorization: `Bearer ${hestia.apiKey}` } })
  expect((await saved.json()).services.sleeper.start).toEqual(['ssh', 'gpu-box', 'cd app && ./run.sh'])
})

test('advanced settings are folded, name what was changed, and open on an error', async ({ page, signIn }) => {
  await signIn(configPage)
  const queue = page.getByLabel('Queue limit', { exact: true })
  await expect(page.getByText('Modified: Stopped exit codes')).toBeVisible()
  await expect(queue).toBeHidden()
  await page.getByLabel('Idle timeout', { exact: true }).fill('7.5')
  await rejectWith(page, { sleeper: [{ loc: ['max_waiting'], msg: 'Input should be greater than 0' }] })
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(queue).toBeFocused()
})

test('a competing API write causes HTTP 412 and the changed-on-disk banner', async ({ page, signIn, hestia, request }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await expect(idle).toHaveValue('5')
  await idle.fill('7.5')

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
  await expect(idle).toHaveValue('7.5')
})

test('leaving a dirty config form asks whether to discard the edits', async ({ page, signIn }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await idle.fill('7.5')
  const services = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Services' })
  const dialog = page.getByRole('dialog')

  await services.click()
  await expect(dialog).toContainText('Discard your changes to hestia.yml?')
  await dialog.getByRole('button', { name: 'Keep editing' }).click()
  await expect(page).toHaveURL(/\/config\/sleeper$/)
  await expect(idle).toHaveValue('7.5')

  await services.click()
  await dialog.getByRole('button', { name: 'Discard changes' }).click()
  await expect(page).toHaveURL(/\/services$/)
})

test('Remove service asks first, then deletes the service from the file and the picker', async ({ page, signIn, hestia }) => {
  await signIn('/config/broken')
  const picker = page.getByRole('navigation', { name: 'Services in hestia.yml' })
  await expect(picker.getByRole('link', { name: /broken/ })).toBeVisible()
  const dialog = page.getByRole('dialog')

  await page.getByRole('button', { name: 'Remove service' }).click()
  await expect(dialog).toContainText('Remove broken from hestia.yml?')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toBeHidden()
  expect(await readFile(hestia.configPath, 'utf8')).toContain('broken:')

  await page.getByRole('button', { name: 'Remove service' }).click()
  await dialog.getByRole('button', { name: 'Remove service' }).click()
  await expect(page.getByText('Service removed', { exact: true })).toBeVisible()
  await expect(page).toHaveURL(/\/config$/)
  await expect(picker.getByRole('link', { name: /broken/ })).toHaveCount(0)
  await expect(picker.getByRole('link', { name: /sleeper/ })).toBeVisible()
  const file = await readFile(hestia.configPath, 'utf8')
  expect(file).not.toContain('broken:')
  expect(file).toContain('sleeper:')
})

/** Answer the next config PUT with the server's 422 for the given issues, by service id. */
async function rejectWith(page: Page, issues: Record<string, { loc: string[]; msg: string }[]>) {
  await page.route(new RegExp(`${configApi}/services/[^/]+$`), route => {
    if (route.request().method() !== 'PUT') return route.fallback()
    return route.fulfill({
      status: 422,
      contentType: 'application/json',
      body: JSON.stringify({ kind: 'invalid_config', message: 'invalid service definitions', issues }),
    })
  }, { times: 1 })
}

test('a 422 on the open service marks its fields and moves focus to the first one', async ({ page, signIn }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Idle timeout', { exact: true })
  const upstream = page.getByLabel('Upstream', { exact: true })
  await idle.fill('7.5')
  await rejectWith(page, { sleeper: [
    { loc: ['upstream'], msg: 'Input should be a valid URL' },
    { loc: ['idle_timeout_s'], msg: 'Input should be greater than 0' },
  ] })
  await page.getByRole('button', { name: 'Save changes' }).click()

  await expect(idle).toHaveAttribute('aria-invalid', 'true')
  await expect(idle).toHaveAccessibleDescription(/Input should be greater than 0/)
  await expect(upstream).toHaveAttribute('aria-invalid', 'true')
  // The first marked field in the form, not the first in the response.
  const first = await page.locator('form [aria-invalid="true"]').first().getAttribute('id')
  await expect(page.locator(`#${first}`)).toBeFocused()
  await expect(page.getByRole('navigation', { name: 'Services in hestia.yml' }).getByRole('link', { name: /sleeper/ })).toContainText('2 errors')

  // Editing a field clears its own error only.
  await idle.fill('8')
  await expect(idle).not.toHaveAttribute('aria-invalid', 'true')
  await expect(upstream).toHaveAttribute('aria-invalid', 'true')
})

test('a 422 on another service shows its badge in the picker, and discarding clears only the open one', async ({ page, signIn }) => {
  await signIn(configPage)
  const picker = page.getByRole('navigation', { name: 'Services in hestia.yml' })
  const sleeper = picker.getByRole('link', { name: /sleeper/ })
  const broken = picker.getByRole('link', { name: /broken/ })
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await idle.fill('7.5')
  await rejectWith(page, {
    broken: [{ loc: ['max_waiting'], msg: 'Input should be greater than 0' }],
    sleeper: [{ loc: ['idle_timeout_s'], msg: 'Input should be greater than 0' }],
  })
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(sleeper).toContainText('1 error')
  await expect(broken).toContainText('1 error')

  // Switching away from the edited service and discarding drops its errors; the other service keeps its own.
  await broken.click()
  await page.getByRole('dialog').getByRole('button', { name: 'Discard changes' }).click()
  await expect(page).toHaveURL(/\/config\/broken$/)
  await expect(sleeper).not.toContainText('error')
  await expect(broken).toContainText('1 error')
  await expect(page.getByLabel('Queue limit', { exact: true })).toHaveAttribute('aria-invalid', 'true')
})

test('a 422 that names only another service points at the picker and leaves focus alone', async ({ page, signIn }) => {
  await signIn(configPage)
  const idle = page.getByLabel('Idle timeout', { exact: true })
  await idle.fill('7.5')
  await rejectWith(page, { broken: [{ loc: ['max_waiting'], msg: 'Input should be greater than 0' }] })
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByText('Fix the service definitions marked in the picker.')).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Services in hestia.yml' }).getByRole('link', { name: /broken/ })).toContainText('1 error')
  await expect(idle).not.toHaveAttribute('aria-invalid', 'true')
  await expect(idle).not.toBeFocused()
})
