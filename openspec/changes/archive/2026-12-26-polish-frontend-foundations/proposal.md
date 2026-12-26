## Why

A code read of `frontend/src` at `28a4262` (2026-12-23) against the transferable checks of the `taste-skill` design skill (motion restraint, reduced motion, one heading scale, checks at 1440 / 1024 / 768 / 390) found three groups of defects. None is visible as a broken screen; each is a place where the rules in `styles.scss` exist and the pages do not follow them.

1. **Document metadata is wrong.** `index.html` declares `lang="en"` and the title `InventoryUi`. `--font-sans` names no CJK face, so with `lang="en"` the browser picks the Han fallback itself and may choose a non-Traditional-Chinese glyph set. `manifest.json` still carries the pre-indigo colours (`theme_color: #007AFF`, `background_color: #F2F2F7`) and `start_url` / `scope` of `/` while the app is served under `<base href="/hub/">`.
2. **Reduced motion has no global floor.** `styles.scss` has no `prefers-reduced-motion` rule. 14 stylesheets that declare a transition or animation carry no rule of their own (`_btn-shape`, `bento`, `seg-toggle`, `sub-nav`, `mobile-nav`, `dashboard`, `ui/timeline`, `app.scss`, `styles.scss` and five more); 12 others do. 12 declarations use `transition: all`.
3. **Values drift from the tokens.** The type ramp has 9 steps; the stylesheets use more than 40 distinct `font-size` values. Radii of 9 / 10 / 11 / 14 / 18 px sit beside the six radius tokens. The phone boundary is written five ways (`759.98px`, `760px`, `759px`, `767.98px`, `768px`); `max-width: 760px` overlaps `min-width: 760px` at exactly 760 px. Overlay `z-index` values (`1100`, `1200`, `10000`) have no named scale.

The owner asked for this draft on 2026-12-24. It has not been reviewed against the rendered app. The counts were re-run on `main` at `41d563ef` (2026-12-25) before work started: `frontend/src` differs from `28a4262` by one spec file, and every count below still holds.

## What Changes

- **Document metadata.** `lang="zh-Hant"`, a real document title, CJK faces in `--font-sans`, manifest colours from the tokens, manifest `start_url` and `scope` resolved under the base href (checked against the deployment, see `design.md` D7), and a `theme-color` meta that follows the resolved theme.
- **Reduced motion.** One global rule in `styles.scss` that shortens every transition and animation under `prefers-reduced-motion: reduce`, with loading indicators kept perceivable. Every `transition: all` names its properties.
- **Token conformance, exact matches first.** Literal values that equal a token are replaced by the token (no pixel changes). One canonical phone boundary. Named `--z-*` tokens with today's values. A scanning spec in `src/app/theme/` (same shape as `bootstrap-grid.spec.ts`) fails on new off-token `font-size`, `border-radius`, phone-boundary and overlay `z-index` values, with an allowlist that only shrinks.
- **Token conformance, non-matching values** (0.72 / 0.78 / 0.8 / 0.82rem, 13 / 14 px, 10 / 14 px radii, …) change pixels, so they waited for the owner's rulings (given 2026-12-25, recorded in `design.md` D2 – D5) and land as their own PR: two added type steps (`--fs-xs`, `--fs-md`), one added radius (`--radius-ctl`), `--fs-micro` at one value, and a written reason for every literal that equals a token and is kept.

## Non-goals

- Re-hueing `--app-danger`, `--app-success`, `--app-warning`, `--app-dividend` (all cool hues today). Separate change; needs the design canvas.
- Removing `bootstrap.min.css` or the unused `bootstrap-icons` import. Separate change; the icon import is a one-line removal and may ride along if the owner prefers.
- Replacing emoji category icons.
- Removing the inventory / shopping-list pages.
- Any layout, copy or colour change.

## Impact

- **Frontend**: `frontend/src/index.html`, `frontend/public/manifest.json`, `frontend/src/styles.scss`, the 12 `transition: all` sites, the 7 files (8 sites) with `max-width: 760px` / `759px`, the 8 files (9 sites) with overlay `z-index`, stylesheets with exact-match literals, new `frontend/src/app/theme/_breakpoints.scss`, `token-conformance.spec.ts` with `token-conformance.allowlist.json`, and `document-meta.spec.ts`.
- **Specs**: `frontend-design-system` (typography stack and type tokens modified; radius tokens modified; reduced motion, token conformance, breakpoints, layer scale added), `frontend-app-shell` (document metadata and manifest added).
- **API / Data / Migration**: none.
