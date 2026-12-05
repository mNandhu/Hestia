import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  globalSetup: './tests/global-setup.ts',
  workers: 2,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0, // a retry that passes is still reported as flaky
  reporter: [['list'], ['html', { open: 'never' }]],
  projects: [{
    name: 'chromium',
    use: { ...devices['Desktop Chrome'], reducedMotion: 'reduce', trace: 'retain-on-failure' },
  }],
})
