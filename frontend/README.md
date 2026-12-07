# Cortex frontend

React 19 + TypeScript + Vite single-page app for Cortex (TASK-12.01, ADR-045).

```powershell
npm ci           # install from the lockfile
npm run dev      # http://localhost:5173
npm run lint     # ESLint (0 warnings allowed) + Prettier check
npm run format   # apply Prettier
npm test         # Vitest (jsdom + Testing Library)
npm run build    # tsc -b + production build into dist/
```

- Styling: Tailwind CSS 4 and shadcn/ui (`components.json`; add components with
  `npx shadcn@latest add <name>`). `@/` points at `src/`.
- TypeScript is pinned to ~6.0 until typescript-eslint supports 7.
- `Dockerfile` builds the app and serves it with an unprivileged Nginx on port 8080
  (`nginx.conf`: SPA fallback, `/healthz`, long-lived caching for hashed assets).

Project-wide setup, decisions and the task plan: see the repository root.
