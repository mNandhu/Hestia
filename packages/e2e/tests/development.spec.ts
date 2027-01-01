// The pages on React's development build, with every option of a service on: nothing may reach the console as an
// error. React reports there what the production build hides, such as two siblings with the same key.
import { writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test } from './fixtures'
import { developmentBuild } from './harness'

test.use({ webDir: developmentBuild })

/** What the page reported, without the browser's own notes on failed responses (401 before sign-in, 503 while waking). */
function consoleErrors(page: Page) {
  const errors: string[] = []
  page.on('console', message => {
    if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) errors.push(message.text())
  })
  page.on('pageerror', error => errors.push(String(error)))
  return errors
}

test('the dashboard reports no errors for a service with every option', async ({ page, hestia, signIn }) => {
  test.slow()
  const errors = consoleErrors(page)
  const panels = async () => {
    await page.waitForTimeout(2500) // the page renders again each second
    expect(errors).toEqual([])
    for (const name of ['Start options', 'Starts and stops', 'Settings', 'Logs'])
      await expect(page.getByRole('heading', { name, exact: true })).toHaveCount(1)
  }
  await signIn('/services/everything')
  await panels()
  await page.getByRole('button', { name: 'Show options' }).click()
  await expect(page.getByText('gamma did not answer')).toBeVisible()
  await page.getByRole('button', { name: 'Show logs' }).click()
  await expect(page.getByLabel('Log of everything')).toContainText('line 400')
  await panels()

  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Awake', { exact: true })).toBeVisible({ timeout: 15_000 })
  await page.getByRole('button', { name: 'Check health' }).click()
  await expect(page.getByText('200 OK')).toBeVisible()
  await panels()

  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByText('Asleep', { exact: true })).toBeVisible()
  await writeFile(join(dirname(hestia.configPath), 'everything.options'), 'nonsense')
  await page.getByRole('button', { name: 'Start', exact: true }).click()
  await expect(page.getByText('Last start failed: choose_failed')).toBeVisible()
  await panels()

  for (const path of ['/services', '/activity', '/config', '/config/everything']) {
    await page.goto(path)
    await expect(page.getByRole('main')).toContainText('everything')
    await page.waitForTimeout(1200)
  }
  expect(errors).toEqual([])
})

test('the starting-up page reports no errors for a service with every option', async ({ page, hestia }) => {
  const errors = consoleErrors(page)
  await page.goto(hestia.proxyUrl + '/services/everything/')
  await page.getByRole('button', { name: /alpha, GPU 0/ }).click()
  await expect(page.getByText('Starting with alpha, GPU 0')).toBeVisible()
  await expect(page.locator('body')).toHaveText('ok', { timeout: 15_000 })
  expect(errors).toEqual([])
})
