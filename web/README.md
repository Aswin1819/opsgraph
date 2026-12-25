# OpsGraph web

Next.js (App Router, TypeScript) frontend for OpsGraph — supplier risk. It reads
everything from the FastAPI backend in `../backend`. UI: Tailwind CSS v4 with
shadcn/ui-style components (Radix primitives, class-variance-authority, lucide
icons), self-hosted Inter, light and dark themes. There is no chart library: bars
and lines are drawn with divs and inline SVG.

## Run

```bash
npm install
npm run dev        # http://localhost:3102, hot reload
# or
npm run build && npm run start   # production build on :3102
```

The backend must be running at `API_URL` (default `http://127.0.0.1:8102`).

Checks: `npm run lint` (ESLint flat config, next core-web-vitals + typescript),
`npm run typecheck` (`tsc --noEmit`), `npm run format` / `npm run format:check`
(Prettier with the Tailwind class-sorting plugin).

## Environment

| Var       | Default                 | Used by                                |
| --------- | ----------------------- | -------------------------------------- |
| `API_URL` | `http://127.0.0.1:8102` | `next.config.ts`, the `/api/*` rewrite |

The browser only ever calls relative `/api/...` URLs. Next rewrites them to
`${API_URL}/api/...`, so the browser needs no CORS.

**`API_URL` is fixed at build time.** `next build` compiles the rewrites into the
build output, so changing `API_URL` when the server starts has no effect. To
point at a different backend, rebuild. In Docker, pass it as a build arg:

```bash
docker build --build-arg API_URL=http://api:8102 -t opsgraph-web .
docker run -p 3102:3102 opsgraph-web
```

The image uses `output: "standalone"` and runs `node server.js` on port 3102.
(`npm run start` still works locally. Next prints a warning that `next start`
is not meant for standalone output. You can ignore it.)

## File map (reading order)

1. `next.config.ts`: the `/api` proxy rewrite and the standalone output.
2. `lib/types.ts`: the shape of every API response, written from real JSON.
3. `lib/api.ts`: `apiFetch` / `apiPost` and the `useApi(path)` hook that every page uses.
4. `lib/format.ts`: money ($1.2M), number, percent and date formatters.
5. `components/ui/`: shadcn/ui-style primitives (Button, Card, Badge, Input/Textarea/NativeSelect, Table, Skeleton, Alert, Tooltip). `lib/utils.ts` has `cn()`.
6. `components/data-display.tsx` (StatusBadge, SourceChip, Kpi, Bars, EmptyState, HelpTip, Mono, JsonDetails, CodeBlock), `components/states.tsx` (skeletons, ErrorState with retry), `components/page-header.tsx`.
7. `components/app-header.tsx`, `components/theme-toggle.tsx`, `components/logo.tsx` and `app/layout.tsx`: the app shell, top nav and theme (an inline script sets `.dark` before first paint; the choice is kept in localStorage).
8. `app/globals.css`: Tailwind import and the design tokens (CSS variables for light and dark, mapped into Tailwind with `@theme`).
9. Pages:
   - `app/page.tsx`: Dashboard. KPIs, the flagged awardees, and breakdowns.
   - `app/suppliers/page.tsx`: Search, filter and paginate suppliers.
   - `app/suppliers/[id]/page.tsx`: One supplier. Its source records, risk signals, awards, and the ER decisions that link the records.
   - `app/pipelines/page.tsx`: Source status, the run trigger (polls every 3 s while a run is going), DQ alerts and checks, and run history.
   - `app/er/page.tsx`: ER stats, the evaluation, the precision/recall sweep chart (SVG), the method and source breakdowns, and the review queue.
   - `app/ask/page.tsx`: Natural-language question to SQL. Shows the proposed SQL, the executed SQL, refusals and the result rows.
10. `app/error.tsx` and `app/not-found.tsx`: the error boundary (with retry) and the 404 page.
11. `Dockerfile`: three stages (deps → build → run).
