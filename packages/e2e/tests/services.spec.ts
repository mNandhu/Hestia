import { expect, serviceRow, test } from './fixtures'

test('copies each service URL from its row without opening the detail page', async ({ page, context, hestia, signIn }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await signIn()

  for (const id of ['sleeper', 'passthrough']) {
    await serviceRow(page, id).getByRole('button', { name: `Copy URL for ${id}` }).click()
    await expect(page).toHaveURL(`${hestia.adminUrl}/services`)
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText()))
      .toBe(`${hestia.proxyUrl}/services/${id}`)
  }
})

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

test('Hestia speaks only while hovered in the Activity empty state', async ({ page, signIn }) => {
  await signIn('/activity')
  await expect(page.getByRole('heading', { name: 'Nothing has woken up yet' })).toBeVisible()
  const speech = page.getByRole('status').filter({ hasText: 'All quiet so far.' })
  await expect(speech).toHaveCount(0)

  const sprite = page.locator('.empty-wrap .pk').first()
  await expect(sprite).toBeVisible()
  const bounds = (await sprite.boundingBox())!
  // Hestia's sprite layers let pointer events pass through.
  await page.mouse.move(bounds.x + bounds.width / 2, bounds.y + 28)
  await expect(speech).toBeVisible()
  await page.mouse.move(0, 0)
  await expect(speech).toHaveCount(0)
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
