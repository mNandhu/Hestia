import { expect, test as base, type Page } from '@playwright/test'
import { createHarness, productionBuild } from './harness'

type Harness = Awaited<ReturnType<typeof createHarness>>

export const test = base.extend<{ webDir: string; hestia: Harness; signIn: (path?: string) => Promise<void> }>({
  webDir: [productionBuild, { option: true }],
  hestia: [async ({ webDir }, use, testInfo) => {
    const hestia = await createHarness(webDir)
    try {
      await use(hestia)
    } finally {
      await hestia.dispose()
      if (testInfo.status !== testInfo.expectedStatus) {
        await testInfo.attach('hestia.log', { body: hestia.log(), contentType: 'text/plain' })
      }
    }
  }, { timeout: 75_000 }],
  baseURL: async ({ hestia }, use) => {
    await use(hestia.adminUrl)
  },
  signIn: async ({ page, hestia }, use) => {
    await use(async (path = '/services') => {
      await page.goto(path)
      await submitKey(page, hestia.apiKey)
      await expect(page).toHaveURL(hestia.adminUrl + path)
      await expect(page.getByRole('status').getByText('connected', { exact: true })).toBeVisible()
    })
  },
})

export { expect }

export async function submitKey(page: Page, key: string) {
  await page.getByLabel('API key').fill(key)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

export function serviceRow(page: Page, id: string) {
  return page.getByRole('row').filter({ has: page.getByRole('link', { name: id, exact: true }) })
}
