import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'
import {
  VERCEL_JSON_PATH,
  readDeploymentConfig,
  validateDeploymentConfig,
  vercelJsonProblems,
} from './scripts/deploymentConfig.mjs'
import fs from 'node:fs'

// Phase 1C: same-origin dev proxy for Cloud Auth routes only (/api/*).
// The browser talks to the Vite origin, so the HttpOnly session cookie is
// first-party (SameSite=Lax works) and CSRF Origin checks see the app origin.
// Existing organizer/converter/optimizer calls are unchanged and still go
// directly to VITE_API_BASE_URL (default http://127.0.0.1:8000).
// TASKPILOT_DEV_API_TARGET is a dev-server setting only; it is NOT exposed to
// the client bundle (no VITE_ prefix).
const devApiTarget = process.env.TASKPILOT_DEV_API_TARGET || 'http://127.0.0.1:8000'

// Production web build (Vercel sets VERCEL=1): the deployment's addresses must be real
// (not the committed *.invalid placeholders) and vercel.json must proxy /api to the same
// API origin. Large uploads go straight to that origin (see src/services/cloudApi.js).
function uploadOrigin() {
  if (!process.env.VERCEL) return ''
  const { apiOrigin } = validateDeploymentConfig(readDeploymentConfig())
  const problems = vercelJsonProblems(JSON.parse(fs.readFileSync(VERCEL_JSON_PATH, 'utf8')), apiOrigin)
  if (problems.length) throw new Error(problems.join('; '))
  if (process.env.VITE_AUTH_API_BASE_URL) {
    throw new Error('VITE_AUTH_API_BASE_URL must be empty on Vercel: the web app uses its same-origin /api proxy.')
  }
  return apiOrigin
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  define: {
    __TASKPILOT_UPLOAD_ORIGIN__: JSON.stringify(uploadOrigin()),
  },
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
    include: ['src/**/*.test.{js,jsx}', 'electron/**/*.test.js', 'scripts/**/*.test.js'],
  },
})
