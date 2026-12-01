# Main serves the researcher workspace only

## Intent

Main holds one product, Lab Factory, and its deployment shows one frontend: the researcher workspace ("What are you investigating?") with work orders inside it. Visitors should not see backend or operator screens, and none of the EVOLVE demo material should remain on main. EVOLVE is kept in an archive branch so nothing is lost.

## Goals

- The repository's deployment serves the researcher workspace (`reference-ui/`, built into `lab-factory/public/research/`) at `/`. This is the deployment on Vercel with Root Directory `lab-factory`.
- Inside the workspace, **Lab operations** shows only **Work orders** (with submission review) and **Reference library**.
- Every other operator screen is unreachable from the frontend: no sidebar entry, no search-palette result, no tab in the embedded reviewer's tab bar, no in-page link, and a direct URL falls back to Work orders. Their code and API stay.
- No EVOLVE code, data, recorded runs, docs, build steps, CI jobs or links remain on main. Everything removed is preserved on `archive/evolve`.
- The standalone Lab Factory web app (`lab-factory/web/`), which runs only on sample data and is not connected to the backend, is archived the same way and removed from main.
- `npm ci && npm start` at the repository root still runs the workspace locally, and every remaining CI job passes.

## Non-goals

- Deleting the hidden screens' code or their API routes. They stay available to agents, workers, the CLI and future use.
- Changing how the workspace looks or behaves apart from the removed entries.
- Connecting `lab-factory/web` to the backend.
- Account-based access control. Hiding is about what the frontend shows, not security; the API stays reachable by URL as before.
- Moving `lab-factory/` to the repository root.

## Anti-goals

- Breaking the API or MCP endpoints that agents and the background worker use (`/api/*`, `/mcp`).
- Breaking work-order detail views. Work orders of any kind (procedure, run plan, analysis app, tabular, B12, honey) still open from the Work orders list.
- Losing EVOLVE history: the archive must exist on GitHub before anything is removed.
- A deployment that builds locally but fails on Vercel, because the build still reaches for removed files.

## Current state

- `/` on the Lab Factory deployment rewrites to `/research/index.html`, the researcher workspace built from `reference-ui/` by `lab-factory/scripts/build_research.mjs`.
- `reference-ui/app/lab-operations.tsx` embeds the reviewer portal (`lab-factory/public/index.html` markup plus `mountReviewer` from `lab-factory/public/app.js`) for these routes: `orders`, `order`, `references`, `analysis`, `context`, `agents`, `b12`, `honey`. `workspace.tsx` adds them to the sidebar ("Lab operations"), headers and search palette.
- The embedded reviewer renders its own tab bar from `index.html`'s `<nav id="nav">`: Work orders, Analysis, References, Honey moisture, B12 analysis, Lab context, Lab memory, Agent access, EVOLVE demos. It shows inside the workspace today.
- The Work orders page links to **Procedure drafts** and **New analysis**. The B12 order view links to "View the recorded EVOLVE dilution experiment" (`app.js` near line 604).
- `lab-factory/public/index.html` is also served on its own as a standalone reviewer page.
- `lab-factory/scripts/build_portal.mjs` builds EVOLVE (the root Next.js app) into `lab-factory/public/evolve/`, verifies its EPR replays, then runs `build_research.mjs`. `serve_portal.py` refuses to start without `public/evolve/`. `lab-factory/vercel.json` has CSP headers for `/evolve/replay.mjs`. `reference-ui/next.config.mjs` proxies `/evolve/*`. `test_hosted_portal.py` serves an archived `/evolve/b12/` page.
- EVOLVE at the repository root: `app/`, `factory/`, `public/`, `.sw-factory/`, `orders/`, `registry/`, `generated/`, `data/`, `fixtures/`, `docs/`, `scripts/`, `tests/` (except `tests/integrated/`), `EVOLVE.md`, `next.config.mjs`, `tsconfig.json`, `pyproject.toml`, `uv.lock`, root `vercel.json`, `playwright.config.mjs`, and the Next/pyodide dependencies in the root `package.json`.
- CI: `.github/workflows/integration.yml` ("EVOLVE integration": Scientific integration, PostgreSQL contracts, and a web job that also builds and runs the Lab Factory integrated browser tests), `lab-factory-backend.yml`, and `lab-factory-web.yml` (lab-factory/web, plus a check of `reference-ui`'s exported skills).
- `reference-ui/scripts/export-skills.mjs` also writes `lab-factory/web/lib/sample/research-skills.json`.
- Three Vercel projects exist: the hand-deployed production project serving `neal-lab-factory.vercel.app`, `scientific-software-factory` (repository root, builds EVOLVE), and `lab-factory` (Root Directory `lab-factory/web`).

## Approaches

1. **Remove EVOLVE from the root and point Vercel at `lab-factory` (chosen).** One dashboard setting (Root Directory `lab-factory`); small, reviewable code change; history intact.
2. Move `lab-factory/` up to the repository root so no dashboard setting is needed. Rejected: hundreds of moved files and path changes across CI, docs and build scripts for one dashboard field.
3. Keep a root `vercel.json` that builds into `lab-factory/` through a shim function. Rejected: fragile and easy to break silently.

## Design

### 1. What the workspace shows

- `labViews` (shown in sidebar, headers and search) becomes `orders`, `order` and `references`. The **Lab operations** sidebar entry stays and opens Work orders.
- Hidden routes (`analysis`, `context`, `agents`, `b12`, `honey`, `memory`, and any other reviewer tab) are not offered anywhere. A direct `#analysis`, `#context`, etc. lands on Work orders.
- The embedded reviewer's tab bar shows only Work orders and References. Removing the other `<a>` entries from `index.html`'s nav is the simplest way, since the workspace imports that markup; `app.js`'s own routing for hidden tabs then falls back to orders when used in the workspace.
- Removed links on visible pages: **New analysis** on the Work orders page (it opens the hidden Analysis screen) and the EVOLVE link on the B12 order view. **Procedure drafts** stays (it belongs to work orders).
- Opening any work order from the list still shows its full detail, including tabular, B12 and honey orders, even though their standalone tabs are hidden.
- The standalone reviewer page is no longer offered: on Vercel, `/index.html` redirects to `/`; the local server does the same. `style.css`, `app.js` and the other assets the workspace loads stay served.
- Consequence to note in the docs: with Lab memory and Agent access hidden, lab memory stewardship and agent setup are done through the CLI and API (`labfactory memory …`, `/api/memory/…`, the MCP connection notes in `lab-factory/README.md`).

### 2. Deployment

- `build_portal.mjs` stops building and staging EVOLVE and only builds the workspace (`build_research.mjs`). The `/evolve/` CSP rules leave `lab-factory/vercel.json`; the `/` rewrite to the workspace stays.
- `serve_portal.py` requires only `public/research/`. `reference-ui/next.config.mjs` stops proxying `/evolve/*`. `lab-factory/.gitignore` drops `/public/evolve/`.
- The root `package.json` keeps only what Lab Factory needs at the root: `build:lab`, `start`, `test:lab` and Playwright for the integrated browser tests. Next, React, pyodide and the EVOLVE scripts go, and `package-lock.json` is regenerated.
- Vercel (done by the owner in the dashboard; listed in the docs and the PR):
  - On the project that serves `neal-lab-factory.vercel.app`: connect this repository, Root Directory `lab-factory`, include files outside the Root Directory (the build reads `reference-ui/`), don't skip builds when only files outside the root change, no command overrides.
  - Disconnect or delete the `scientific-software-factory` and `lab-factory` projects, whose sources leave main and whose builds would fail.

### 3. EVOLVE to storage

- Before any removal, push branch `archive/evolve` at main's current head (`5f63b41`), which holds EVOLVE and `lab-factory/web` intact.
- Remove the EVOLVE paths listed under Current state. `tests/integrated/` and `playwright.integrated.config.mjs` stay (they test Lab Factory). `.agents/` and `skills-lock.json` stay: they configure the Software Factory tooling, not the demo.
- Remove EVOLVE mentions from Lab Factory code, tests and docs (the files listed under Current state, plus the README files and `lab-factory/docs/hosted.md`). Historical specs and plans under `lab-factory/docs/` are records and stay as written.
- `lab-factory/src/lab_codex_worker` stays (Lab Factory uses it); its docstring stops mentioning EVOLVE.

### 4. Lab Factory web to storage

- Remove `lab-factory/web/` and `.github/workflows/lab-factory-web.yml`.
- `reference-ui/scripts/export-skills.mjs` stops writing into `lab-factory/web/`, and its `--check` moves to a Lab Factory workflow.

### 5. CI

- Remove `integration.yml`.
- A Lab Factory workflow builds the workspace (`npm run build:lab`), runs the integrated browser tests (`npm run test:lab`), runs `reference-ui`'s typecheck, node tests and skills export check, and the existing backend workflow keeps running the Python suite. Path filters cover `lab-factory/**`, `reference-ui/**`, `tests/integrated/**`, the root `package*.json` and the workflow files.

### 6. Docs

- The root `README.md` describes Lab Factory only: run it locally, what the workspace contains, where the archive is.
- `lab-factory/README.md` and `lab-factory/docs/hosted.md`: no EVOLVE, the Vercel Git setup above, and the CLI/API route for memory stewardship and agent setup.

## Constraints

- The archive branch must be pushed and verified on GitHub before removal commits are pushed.
- All work happens on a branch and lands through one pull request; nothing is pushed to main directly.
- The workspace must keep the reviewer portal's existing Content-Security-Policy (self-only scripts).

## Verification

- Python backend suite, `reference-ui` typecheck and node tests, integrated browser tests, and `npm run build:lab` all pass.
- A browser check of the built site: `/` shows the workspace; Lab operations shows only Work orders and Reference library in the sidebar, palette and embedded tab bar; `#analysis`, `#context`, `#agents`, `#b12`, `#honey`, `#memory` land on Work orders; `/index.html` and `/evolve/` don't show the reviewer page or EVOLVE; a B12 and a tabular work order still open from the list; `/api/session` and `/mcp` respond.
- `git grep -i evolve` on main finds only historical specs and plans and the archive pointer in the README.

## Left to the builder

- The exact mechanism for hiding the reviewer's tabs and routes, as long as the result matches section 1.
- How the redirect for `/index.html` is written on Vercel and in `serve_portal.py`.
- Splitting the work between agents and the order of commits, as long as the archive comes first.
