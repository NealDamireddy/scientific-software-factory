# Shared Page Header Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every research-workspace page renders its header through one `PageHeader` component, the breadcrumb lives in that header, and the top bar shrinks to the mobile menu plus the data-source badge.

**Architecture:** A presentational React component in `reference-ui/app/page-header.tsx` with styles appended to `workspace.css`. `workspace.tsx`, `extensions.tsx`, `research-workflows.tsx`, `project-investigations.tsx` and `experiment-detail.tsx` replace their hand-built heads with it. Behaviour is pinned by a new Playwright spec run against the built portal.

**Tech Stack:** Next 16 / React 19 (reference-ui), lucide-react icons, Playwright integrated tests (`tests/integrated`, served by `lab-factory/scripts/serve_portal.py`).

**Spec:** `docs/superpowers/specs/2026-12-01-page-header-design.md`

## Global Constraints
- Breadcrumb is `<nav aria-label="Breadcrumb">`; ancestors are `<button>`s; a current item is `<span aria-current="page">`. Only one Breadcrumb landmark per page.
- On experiment pages the Breadcrumb holds exactly one button: the project.
- `compose()` in `tests/integrated/investigations.spec.mjs` clicks `main` buttons named exactly "New experiment" / "Add work"; keep those inside `main`.
- No text below 12px (PR #51). Top bar height 48px.
- Lab operations (`labView`) keeps its embedded header.

## Review Focus
- Long titles (a 200-character experiment question): title wraps, actions drop below, no horizontal overflow at 390px — Task 1 test.
- Page with no actions and no crumbs (Connectors when empty): header still aligns with content column — covered by screenshots in Task 4.
- Phone (≤760px): top bar keeps the menu button and badge on one row — Task 4 screenshot check.
- Scoped composer for a project with a long name: crumb truncates rather than pushing the heading — Task 2 test.
- Keyboard: breadcrumb buttons reachable by Tab before the title's actions — Task 2 test.

---

### Task 1: Component, slim top bar, top-level pages

**Files:**
- Create: `reference-ui/app/page-header.tsx`
- Modify: `reference-ui/app/workspace.tsx` (top bar ~824-843; experiments, instruments, knowledge heads), `reference-ui/app/extensions.tsx:245-271`, `reference-ui/app/workspace.css` (append `.ws-pageheader*`, shrink `.ws-topbar`)
- Test: `tests/integrated/page-header.spec.mjs`

**Interfaces:**
- Produces: `export type Crumb = {label: string; onClick?: () => void}` and `export default function PageHeader(props: {crumbs?: Crumb[]; title: React.ReactNode; status?: React.ReactNode; meta?: React.ReactNode; description?: React.ReactNode; actions?: React.ReactNode}): JSX.Element` and `export function Breadcrumb({crumbs}: {crumbs: Crumb[]}): JSX.Element`.

- [ ] **Step 1: Write failing tests** in `page-header.spec.mjs`:
  - `top-level pages name themselves once`: for `#instruments`, `#knowledge`, `#experiments`, `#connectors`, `#skills` → `getByText(<name>, {exact:true})` count is 1 inside `main`; `header.ws-topbar` contains no text other than the badge.
  - `top bar shows the data-source badge`: `#instruments` → topbar text "Lab Factory" and no `button`; `#connectors` → `button` "Simulation mode" opens dialog "Simulation mode".
  - `long titles wrap at 390px`: viewport 390×844, `#experiment/vitamin-b12-concentration`, `document.documentElement.scrollWidth <= 390`.
- [ ] **Step 2: Build and run** `npm run build:lab` then `npx playwright test --config <scratch config> tests/integrated/page-header.spec.mjs` — expect the first two to FAIL.
- [ ] **Step 3: Implement** `PageHeader` / `Breadcrumb`; top bar = menu button + badge (badge rule unchanged: `labView` or the Lab Factory sections list → static span "Lab Factory", else Simulation mode button); replace heads on experiments (no project), instruments, knowledge, connectors, skills. Drop their eyebrows.
- [ ] **Step 4: Rebuild, rerun** — PASS.
- [ ] **Step 5: Commit** `Add a shared page header and slim the top bar`.

### Task 2: Nested workspace pages and the scoped composer

**Files:**
- Modify: `reference-ui/app/workspace.tsx` (project head, instrument profile, article, scoped composer), `reference-ui/app/project-investigations.tsx:283-290` (add `projectTitle: string` prop), `reference-ui/app/research-workflows.tsx:83-92,211,261,359`
- Test: `tests/integrated/page-header.spec.mjs`

**Interfaces:**
- Consumes: `PageHeader`, `Breadcrumb`, `Crumb` from Task 1.
- Produces: `ProjectInvestigations` gains `projectTitle: string`.

- [ ] **Step 1: Write failing tests**:
  - `instrument and article pages crumb back to their list`: open the UV–Vis instrument row from `#instruments` → Breadcrumb has one button "Instruments", clicking returns to `#instruments`; same for a guide from `#knowledge` → "Lab knowledge".
  - `scoped composer keeps its project crumb`: create project via API (as investigations.spec does), go to `#home/lab:<id>` → Breadcrumb button = project title, `span[aria-current=page]` "New experiment"; Tab from body reaches the crumb button before the textarea.
  - `long project names truncate in the crumb`: project titled 120 chars → crumb button's `scrollWidth > clientWidth` is allowed but `main` has no horizontal overflow.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement**: project page `PageHeader` title = project title, `meta` = lab name when it differs, actions = New experiment; project experiment page `crumbs=[{label: projectTitle, onClick: () => open()}]`; instrument profile / article crumbs; article `meta` = category; research-workflows `Header` becomes `PageHeader` with `crumbs` to the list on detail views (`go(kind)`); scoped composer renders `<Breadcrumb>` above its heading and drops `ws-back`.
- [ ] **Step 4: Rebuild, run new spec + `investigations.spec.mjs`** — PASS.
- [ ] **Step 5: Commit** `Use the page header on project, profile, article and workflow pages`.

### Task 3: Seeded experiment detail

**Files:**
- Modify: `reference-ui/app/experiment-detail.tsx:550-600`, `reference-ui/app/experiment-detail.css:66-140`
- Test: `tests/integrated/page-header.spec.mjs`

**Interfaces:**
- Consumes: `PageHeader` from Task 1. `ExperimentDetail` keeps its `onBack` prop (used as the crumb's onClick).

- [ ] **Step 1: Failing test** `seeded experiment uses the shared header`: `#experiment/vitamin-b12-concentration` → Breadcrumb has exactly one button "B12 quantification", no "Back to" button, heading "Vitamin B12 concentration", text "Verified" and "UV–Vis spectrometer" inside `header.ws-pageheader`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement**: `crumbs=[{label: e.project, onClick: onBack}]`, `status` = existing `.ex-status` span, `meta` = existing `.ex-meta` content, `actions` = edit-objective icon button when Draft; delete `ex-back`, `ex-breadcrumb` markup.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `Render the seeded experiment header with the shared component`.

### Task 4: Clean up and verify

**Files:**
- Modify: `reference-ui/app/workspace.css` (remove `.ws-crumbs*`, `.ws-eyebrow` if unused, `.ws-back` if unused), `reference-ui/app/experiment-detail.css` (remove `.ex-back`, `.ex-breadcrumb`)

- [ ] **Step 1:** `grep -rn "ws-crumbs\|ws-eyebrow\|ws-back\|ex-back\|ex-breadcrumb" reference-ui/app/*.tsx` → remove the CSS for any class with no hits.
- [ ] **Step 2:** `npm run build:lab`; full integrated suite → 18 + new tests pass.
- [ ] **Step 3:** Screenshot every sidebar route plus instrument, article, project experiment and seeded experiment at 1440/768/390; check min font ≥12px and no horizontal overflow (scratch `after.js`).
- [ ] **Step 4: Commit** `Remove header styles the shared component replaced`.
