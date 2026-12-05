import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parseEnv } from 'node:util'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The management API in dev (`just dev`): HESTIA_ADMIN_URL, else the gateway's HESTIA_ADMIN_PORT, read the way
// the gateway reads it (the environment, then the repo's .env; not Vite's .env.local and friends). Only these two
// names are kept, so HESTIA_API_KEY stays out of Vite's config and its debug logs.
const dotenv = fileURLToPath(new URL('../../.env', import.meta.url))
const file = existsSync(dotenv) ? parseEnv(readFileSync(dotenv, 'utf8')) : {}
const setting = (name: string) => process.env[name] ?? file[name]
const api = setting('HESTIA_ADMIN_URL') ?? `http://127.0.0.1:${setting('HESTIA_ADMIN_PORT') ?? 8081}`

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Keep the browser's Host: the backend's origin check (api/csrf.py) compares
    // Origin with Host, so a rewritten Host would 403 every login and mutation.
    proxy: { '/api': { target: api, changeOrigin: false } },
  },
  build: {
    // Inside the Python package: the backend serves it on the management port.
    outDir: fileURLToPath(new URL('../backend/src/hestia/web', import.meta.url)),
    emptyOutDir: true,
  },
})
