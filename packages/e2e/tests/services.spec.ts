import { expect, serviceRow, test } from './fixtures'

test('rows show service states and update live after a start', async ({ page, signIn }) => {
  await signIn()
  const sleeper = serviceRow(page, 'sleeper')
  await expect(sleeper.getByText('Asleep', { exact: true })).toBeVisible()
  await expect(serviceRow(page, 'broken').getByText('Asleep', { exact: true })).toBeVisible()
  await expect(serviceRow(page, 'passthrough').getByText('Not managed', { exact: true })).toBeVisible()

  const documentStarted = await page.evaluate(() => performance.timeOrigin)
  await sleeper.getByRole('button', { name: 'Start sleeper', exact: true }).click()
  await expect(sleeper.getByText('Waking', { exact: true })).toBeVisible()
  await expect(sleeper.getByText('Awake', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => performance.timeOrigin)).toBe(documentStarted)
})

test('a failed start is visible on the row and in Activity', async ({ page, signIn }) => {
  await signIn()
  const broken = serviceRow(page, 'broken')
  await broken.getByRole('button', { name: 'Start broken', exact: true }).click()
  await expect(broken.getByText('Failed', { exact: true })).toBeVisible()
  await expect(broken.getByText('command_failed, exit 1')).toBeVisible()

  await page.getByRole('link', { name: 'Activity' }).click()
  const event = page.getByRole('listitem').filter({ hasText: 'broken failed to wake' })
  await expect(event).toContainText('command_failed, exit 1')
})

test('search narrows the rows and the status filter survives a reload', async ({ page, signIn }) => {
  await signIn()
  const search = page.getByRole('textbox', { name: 'Search services' })
  await search.fill('pass')
  await expect(serviceRow(page, 'passthrough')).toBeVisible()
  await expect(serviceRow(page, 'sleeper')).toHaveCount(0)
  await expect(serviceRow(page, 'broken')).toHaveCount(0)

  await search.clear()
  const asleep = page.getByRole('button', { name: /^Asleep/ })
  await asleep.click()
  await expect(page).toHaveURL(/\?filter=asleep$/)
  await page.reload()
  await expect(asleep).toHaveAttribute('aria-pressed', 'true')
  await expect(serviceRow(page, 'sleeper')).toBeVisible()
  await expect(serviceRow(page, 'broken')).toBeVisible()
  await expect(serviceRow(page, 'passthrough')).toHaveCount(0)
})
