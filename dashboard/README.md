# Admin Console (dashboard)

React 18 + TypeScript + Vite admin console for ProxyPool Architect.

- **Routing**: React Router 6 (`BrowserRouter`, basename `/console/`) with real URLs and a session
  guard. Anonymous visitors never reach this bundle: the backend serves the standalone neutral
  login page (`../login.html`) at `/` and protects `/console/` and `/console/assets/*`.
- **Data layer**: TanStack Query 5 (caching, invalidation after mutations, 401 handling) on top of
  `src/api/http.ts` and typed endpoint helpers in `src/api/endpoints.ts`.
- **State**: Zustand stores for auth session status (`src/stores/auth.ts`) and UI preferences
  (`src/stores/ui.ts`: light/dark theme, zh-CN/en language persisted in localStorage).
- **UI**: Ant Design 5 with `App` context for messages/modals, `ConfigProvider` for theme and
  locale, responsive collapsible sider, Tables, Drawers and Forms.

## Commands

```bash
pnpm install
pnpm dev      # http://localhost:5173/console/ (proxies /api to http://127.0.0.1:8000)
pnpm build    # emits dist/ with asset URLs under /console/assets/
pnpm lint     # tsc --noEmit
pnpm test     # vitest
```

For local development start the backend at `http://127.0.0.1:8000` (serves the login page and the
API), sign in at `http://localhost:8000/`, then open `http://localhost:5173/console/` or use the
built console directly from the backend at `http://localhost:8000/console/`.

## Environment

```env
VITE_API_BASE_URL=/api          # override prefix when the API is elsewhere
VITE_API_REQUEST_TIMEOUT_MS=15000
```

There is no mock mode: the console always talks to the live backend and relies on the session
cookie (`admin_session` unless changed via `AUTH_SESSION_COOKIE_NAME`).

## Layout

```text
src/
  api/http.ts            fetch wrapper: timeout, error parsing, 401 handler
  api/endpoints.ts       typed API functions
  stores/auth.ts         session status + redirect on unauthorized
  stores/ui.ts           theme + language
  i18n/                  translations (zh-CN/en) and context
  router.tsx             route table + RequireAuth
  layouts/AdminLayout.tsx
  pages/                 Overview, Proxies, Providers, Rules, ApiKeys, Geo,
                         Validation, Logs, Settings, Doc, NotFound
  components/            PageHeader, StatusTag, CopyButton
```
