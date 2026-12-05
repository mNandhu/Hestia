import { expect, serviceRow, test } from './fixtures'

test('the dashboard shows stale state during a backend restart and reconnects', async ({ page, signIn, hestia }) => {
  await signIn()
  const sleeper = serviceRow(page, 'sleeper')
  const start = sleeper.getByRole('button', { name: 'Start sleeper', exact: true })
  const stale = page.getByText('Connection lost. Showing the last known state while Hestia reconnects.')

  await expect(start).toBeEnabled()
  await hestia.stop()
  await expect(stale).toBeVisible()
  await expect(sleeper.getByText('Asleep', { exact: true })).toBeVisible()
  await expect(start).toBeDisabled()

  await hestia.restart()
  // Lasting state first; the "Reconnected" toast only shows for a moment, so it isn't the proof.
  await expect(stale).toBeHidden({ timeout: 15_000 })
  await expect(page.getByRole('status').getByText('connected', { exact: true })).toBeVisible()
  await expect(start).toBeEnabled()
})
