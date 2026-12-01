# Shared page header for the research workspace

## Intent
The UI review (finding 11) found every workspace page builds its own header, and most pages
name themselves twice: once in the top bar ("Instruments Lab Factory") and again as the h1.
One `PageHeader` component gives every page the same breadcrumb, title, status, meta line,
description and actions, in the same places.

## Decided (user)
- **Approach A:** the breadcrumb moves out of the top bar and into the page header, directly
  above the title. The top bar becomes a slim strip holding only the mobile menu button and
  the data-source badge.
- Lab operations keeps its own embedded header for now; it is covered by the follow-up that
  brings Lab operations into the workspace's visual style.
- Built on a local `claude/page-header` branch, then added to PR #51.

## Goals
- One component, `reference-ui/app/page-header.tsx`, used by: All experiments, project,
  project experiment, seeded experiment detail, instruments, instrument profile, lab
  knowledge, knowledge article, connectors, skills, analysis apps / stage plots / procedures
  (list and detail).
- Each page title appears once.
- The breadcrumb stays a `navigation` landmark named "Breadcrumb"; ancestors are buttons,
  the current page (when shown) is plain text with `aria-current="page"`. On experiment pages
  it holds exactly one button, the project (integrated tests rely on this).

## Non-goals
- Lab operations' embedded header (separate app).
- Routing changes (real links, per-route document titles) — separate finding.
- New copy beyond moving existing labels.

## Anti-goals
- A header that differs per page in layout or spacing.
- Losing information the old headers carried (project lab name, experiment status and
  instrument line, the Simulation mode explanation).

## Design (builder's calls, marked)
- **Props:** `crumbs?: {label, onClick?}[]`, `title`, `status?` (node beside the title),
  `meta?` (node line under the title), `description?` (lede), `actions?` (node, right-aligned,
  wraps under the title on narrow screens). Renders a `<header className="ws-pageheader">`.
- **Breadcrumbs (my call):** top-level sidebar pages show none. Nested pages show their
  ancestors only: experiment → project; instrument → Instruments; article → Lab knowledge;
  workflow detail → its list. The scoped composer (new experiment / add work) keeps
  `Project › New experiment` above its centred heading, using the same breadcrumb element.
- **Eyebrows (my call):** the "Workspace" / "Project" / "Instrument profile" eyebrows go; the
  breadcrumb or the sidebar already gives that context. An article keeps its category as the
  meta line. A project's lab name, when it differs from the title, moves to the meta line.
- **Experiment detail (my call):** the separate "Back to …" link and breadcrumb row merge into
  the header breadcrumb; status badge → `status`; instrument / data line → `meta`.
- **Top bar (my call):** 48px; mobile menu on the left (phones only), data-source badge on the
  right on every page: "Simulation mode" (button, opens the existing explanation) on simulated
  pages, "Lab Factory" (static, not a button) on Lab Factory–backed pages, as today.

## Left to the builder
Spacing values within the 12px-minimum scale from PR #51; CSS cleanup of now-unused
`ws-eyebrow`, `ws-crumbs`, `ex-back`, `ex-breadcrumb` rules once nothing uses them.

## Approaches considered
- **A. Merge top bar breadcrumb into the page header (chosen).** Removes the doubled name and
  lets the experiment page use the same component.
- **B. Keep both layers, standardise only the in-page header.** Less change; the name still
  appears twice.
