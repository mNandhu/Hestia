import { existsSync } from 'node:fs'
import { expect, serviceRow, test } from './fixtures'

// The marker file is the service: the stop command removes it, so it existing proves nothing stopped yet.
test('Stop drains an in-flight proxy request before putting the service to sleep', async ({ page, signIn, hestia }) => {
  await signIn()
  const response = await fetch(hestia.proxyUrl + '/services/sleeper/hold', { signal: AbortSignal.timeout(15_000) })
  try {
    expect(response.ok).toBe(true)
    const sleeper = serviceRow(page, 'sleeper')
    await expect(sleeper.getByText('Serving 1', { exact: true })).toBeVisible()
    await sleeper.getByRole('button', { name: 'Stop sleeper' }).click()

    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('1 request in flight')
    await expect(dialog).toContainText('Hestia lets the one in flight finish first')
    await dialog.getByRole('button', { name: 'Stop when they finish' }).click()
    await expect(sleeper.getByText('Waiting for requests to finish', { exact: true })).toBeVisible()
    await expect(sleeper.getByText('Letting 1 finish', { exact: true })).toBeVisible()
    expect(existsSync(hestia.marker)).toBe(true) // still up: the stop waits for the request

    hestia.release()
    expect(await response.text()).toBe('held\nreleased\n')
    await expect(sleeper.getByText('Asleep', { exact: true })).toBeVisible()
    expect(existsSync(hestia.marker)).toBe(false)
  } finally {
    hestia.release()
    if (!response.bodyUsed) await response.body?.cancel()
  }
})

test('Cancel leaves a busy service alone; Stop now stops it with the request still open', async ({ page, signIn, hestia }) => {
  await signIn()
  const response = await fetch(hestia.proxyUrl + '/services/sleeper/hold', { signal: AbortSignal.timeout(15_000) })
  try {
    const sleeper = serviceRow(page, 'sleeper')
    await expect(sleeper.getByText('Serving 1', { exact: true })).toBeVisible()
    const dialog = page.getByRole('dialog')

    await sleeper.getByRole('button', { name: 'Stop sleeper' }).click()
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toBeHidden()
    await expect(sleeper.getByText('Serving 1', { exact: true })).toBeVisible()
    expect(existsSync(hestia.marker)).toBe(true)

    await sleeper.getByRole('button', { name: 'Stop sleeper' }).click()
    await dialog.getByRole('button', { name: 'Stop now' }).click()
    await expect(sleeper.getByText('Asleep', { exact: true })).toBeVisible()
    expect(existsSync(hestia.marker)).toBe(false)
  } finally {
    hestia.release()
    if (!response.bodyUsed) await response.body?.cancel()
  }
})

test('A stop that waits can be forced from the Stop now button', async ({ page, signIn, hestia }) => {
  await signIn()
  const response = await fetch(hestia.proxyUrl + '/services/sleeper/hold', { signal: AbortSignal.timeout(15_000) })
  try {
    const sleeper = serviceRow(page, 'sleeper')
    await expect(sleeper.getByText('Serving 1', { exact: true })).toBeVisible()
    const dialog = page.getByRole('dialog')
    await sleeper.getByRole('button', { name: 'Stop sleeper' }).click()
    await dialog.getByRole('button', { name: 'Stop when they finish' }).click()
    await expect(sleeper.getByText('Waiting for requests to finish', { exact: true })).toBeVisible()

    // The waiting stop's button is now the override.
    await sleeper.getByRole('button', { name: 'Stop now sleeper' }).click()
    await expect(dialog).toContainText('1 request in flight may break')
    await dialog.getByRole('button', { name: 'Stop now' }).click()
    await expect(sleeper.getByText('Asleep', { exact: true })).toBeVisible()
    expect(existsSync(hestia.marker)).toBe(false)
  } finally {
    hestia.release()
    if (!response.bodyUsed) await response.body?.cancel()
  }
})
