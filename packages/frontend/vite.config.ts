import { fileURLToPath } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The management API in dev (`just dev`).
const api = process.env.HESTIA_ADMIN_URL ?? 'http://127.0.0.1:8081'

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
