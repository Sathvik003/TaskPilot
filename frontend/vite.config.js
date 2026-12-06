import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

// Phase 1C: same-origin dev proxy for Cloud Auth routes only (/api/*).
// The browser talks to the Vite origin, so the HttpOnly session cookie is
// first-party (SameSite=Lax works) and CSRF Origin checks see the app origin.
// Existing organizer/converter/optimizer calls are unchanged and still go
// directly to VITE_API_BASE_URL (default http://127.0.0.1:8000).
// TASKPILOT_DEV_API_TARGET is a dev-server setting only; it is NOT exposed to
// the client bundle (no VITE_ prefix).
const devApiTarget = process.env.TASKPILOT_DEV_API_TARGET || 'http://127.0.0.1:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': {
        target: devApiTarget,
        changeOrigin: false,
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.js'],
    // electron/** tests run in Node (each file sets `@vitest-environment node`)
    include: ['src/**/*.test.{js,jsx}', 'electron/**/*.test.js'],
  },
})
