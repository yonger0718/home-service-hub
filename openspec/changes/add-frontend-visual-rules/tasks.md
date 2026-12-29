## 1. Rules and docs

- [x] Owner rulings of 2026-12-29 recorded (design D1 – D4)
- [x] `frontend-design-system` delta: seven 「視覺規則：…」 requirements and 「交付前視覺驗收」
- [x] `CLAUDE.md`: 「前端視覺規則」 summary pointing at the spec

## 2. Audit

- [x] Read `frontend/src/app` and `frontend/src/styles.scss` against the rules; list file, line, rule and intended fix, outside the repository (no frontend code changed)
- [x] Owner rulings on audit findings recorded (design D5, 2026-12-29)

## 3. Fixes, one PR per batch, batch 1 in two PRs (batch 1 may precede the dividends page PR 3; batch 2 onward after it merges)

Every batch runs `npm test` and `npm run build`, passes the token conformance scan (allowlists only shrink), and completes the visual check of 「交付前視覺驗收」 (invented seed data, 1440 / 820 / 390 px, light and dark; screenshots shown to the owner outside the repository and outside the PR; PR lists pages, widths, themes and result only).

- [ ] Batch 1 — Objective items, in two PRs (1a: shell and shared UI; 1b: the rest, after 1a merges): contrast (A1 light `--app-text-muted: #5f6673` + `contrast.spec.ts`, A2 dark text token on `--app-primary-soft` without touching `--app-primary`, `mobile-nav`, `settings`, non-disabled text `opacity`), `tabular-nums`, hard-coded shadows and colours, misleading status copy (`accounting-settings.html:387-390`), `report-math.ts` → `formatMoney`/`formatPct` with equivalence tests (except `-0`/`-0.0%`), and confirmed dead code (unused `item-list` dialog, `.rp-soon`)
- [ ] Batch 2 — Standalone PrimeNG → `app-*` PR (`realized-pnl`, `portfolio/accounts`), with keyboard and interaction tests, separate from style tweaks
- [ ] Batch 3 — Styling, alignment, nested radii and spacing: B4 nested surfaces (`recon-flow`, `einvoice-flow`, `einvoice-unmatched`) with before/after screenshots shown to the owner; B5 secondary weights (`500`/`600`) and inline SVGs with matching PrimeIcons; exact `--space-*` literals replaced, non-exact literals (`10/14/18/28px`, etc.) with before/after screenshots shown to the owner (keep if shift is visible); calendar corner dots shape and `seg-toggle` inactive weight each have two screenshot options shown to the owner for selection before editing
- [ ] Batch 4 — Dividends page (`dividend-list`), after the dividends page PR 3 merges
- [ ] Batch 5 (PR 6) — Final cleanup: A3 `--z-nav: 1000` (shrink `Z_ALLOWLIST`), empty `app.scss` and shrink allowlists after zero-reference check, and remove `networth-chart`, `corporate-actions-panel` and `shared/list-item` after zero-reference check
- [ ] Archive this change when the fixes it covers are merged
