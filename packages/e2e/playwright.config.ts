import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  globalSetup: './tests/global-setup.ts',
  workers: 2,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0, // use a retry to distinguish flaky from repeatable failures
  failOnFlakyTests: Boolean(process.env.CI),
  reporter: [['list'], ['html', { open: 'never' }]],
  projects: [{
    name: 'chromium',
    use: { ...devices['Desktop Chrome'], reducedMotion: 'reduce', trace: 'retain-on-failure' },
  }],
})
