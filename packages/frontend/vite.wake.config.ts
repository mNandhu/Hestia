import { fileURLToPath } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The "starting up" page (P5.5): its own small build, served by the proxy listener under /_hestia/ (so its
// asset URLs can't collide with the dashboard's or a service's). Runs after the dashboard build, into its folder.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: '/_hestia/',
  build: {
    outDir: fileURLToPath(new URL('../backend/src/hestia/web/_hestia', import.meta.url)),
    emptyOutDir: true,
    rollupOptions: { input: fileURLToPath(new URL('wake.html', import.meta.url)) },
  },
})
