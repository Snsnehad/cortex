import path from 'node:path'

import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@': path.resolve(import.meta.dirname, './src') },
  },
  // The API must share the page's origin (refresh cookie: SameSite=Strict, Path=/api/v1/auth),
  // so the dev server forwards /api to the backend (TASK-12.02).
  server: {
    proxy: {
      '/api': {
        target: process.env.CORTEX_API_PROXY_TARGET ?? 'http://127.0.0.1:8000',
        changeOrigin: false,
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    // `npm run test:coverage` (TASK-12.12): the API services, stores and shared libraries and
    // hooks must stay at 80 % or more; pages and components are covered by their own tests.
    coverage: {
      provider: 'v8',
      include: ['src/api/**/*.ts', 'src/stores/**/*.ts', 'src/lib/**/*.ts', 'src/hooks/**/*.ts'],
      exclude: ['**/*.test.ts', '**/*.d.ts'],
      reporter: ['text', 'html'],
      thresholds: { statements: 80, branches: 80, functions: 80, lines: 80, perFile: true },
    },
  },
})
