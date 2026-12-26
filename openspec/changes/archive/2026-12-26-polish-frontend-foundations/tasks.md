## 1. Document metadata (PR A)

- [x] `index.html`: `lang="zh-Hant"`, title `HomeHub`, `<meta name="theme-color">` set by the pre-paint script for the resolved theme
- [x] `AppearanceService`: update the `theme-color` meta when the theme changes
- [x] `styles.scss`: add `"PingFang TC", "Noto Sans TC", "Microsoft JhengHei"` to `--font-sans` (design D8)
- [x] Confirm on the deployment how `/` and `/hub/` are served (done 2026-12-25, design D7: `/` is another application, no redirect)
- [x] Set manifest `start_url` and `scope` to `./` (design D7)
- [x] `manifest.json`: `theme_color` and `background_color` `#f1f3f6`
- [x] Add `src/app/theme/document-meta.spec.ts`: lang, title, font stack contains a Traditional Chinese face, manifest and meta colours equal the `--app-bg` values

## 2. Reduced motion (PR A)

- [x] `styles.scss`: add the global `prefers-reduced-motion: reduce` rule (design D1)
- [x] Keep `skel-shimmer`, `p-progressspinner` and the `busy` primitive perceivable under reduced motion
- [x] Replace the 12 `transition: all` declarations with named properties (`styles.scss` ×3, `app.scss`, `item-list.scss` ×2, `_btn-shape.scss`, `bento.scss`, `seg-toggle.scss`, `sub-nav.scss`, `ui/timeline/timeline.scss`, `import.scss`)
- [x] Add a spec: `styles.scss` carries the global rule; no stylesheet under `src/` declares `transition: all`
- [x] Manual check with the OS setting on: sheet open / close, toast, sidebar collapse, calendar day change, recon flow advance, a skeleton and a spinner (owner, on a phone, 2026-12-25)

## 3. Token conformance, exact matches (PR B)

- [x] Replace exact-match `font-size` and `border-radius` literals with tokens (design D2 table); drop the mismatched `var(…, fallback)` fallbacks (353 declarations in 78 files, 35 of them fallbacks; counts in design D2)
- [x] Add `src/app/theme/_breakpoints.scss`; move the 8 `max-width: 760px` / `759px` sites (7 files) to the `phone` mixin; review the Bootstrap-era boundaries (design D5: reviewed, none folded, each listed with its reason)
- [x] Add `--z-sheet`, `--z-picker`, `--z-toast` and use them at the 9 overlay sites (design D6)
- [x] Add `src/app/theme/token-conformance.spec.ts` with a shrinking allowlist for `font-size`, `border-radius`, phone boundary and overlay `z-index` (the type-size and radius list is `token-conformance.allowlist.json`)
- [x] `npm test` and the production build (`npx ng build`); confirm no `anyComponentStyle` budget warning is new
- [x] `reduced-motion.spec.ts` (PR A review): a `transition` part made only of times, easings and `var()` words names no property and is flagged

## 4. Token conformance, non-matching values (PR C, after rulings)

- [x] Owner rulings on design D3 (type steps) and D4 (radii); record them in `design.md` (ruled 2026-12-25: two steps, 13 px and 14 px; radii as drafted; recorded under D2, D3, D4 and D5)
- [x] Bootstrap-era width queries kept in PR B (design D5, as built): decided 2026-12-25, kept. None is folded or removed; they stay on the width allowlist with their reasons
- [x] Decide the exact matches the D2 table does not name (`20px`, `1.75rem` / `28px`, `2rem` / `32px` type, `24px` sheet radius) and the `--fs-micro` override of the accounting layout (ruled 2026-12-25: the token only where the purpose matches, otherwise the literal with a written reason; `--fs-micro` is `0.72rem` everywhere and the override is gone)
- [x] Add the agreed tokens (`--fs-xs`, `--fs-md`, `--radius-ctl`); snap the clusters; shrink the allowlist (351 declarations in 77 files; type 476 → 184 listed, radius 164 → 105; counts and pixel shifts in design D2, D3 and D4)
- [x] `token-conformance.allowlist.json` carries a reason for every listed value that equals a token or was snapped to one; `token-conformance.spec.ts` requires it
- [x] Rendered check at 1440, 1024, 768 and 390, light and dark: accounting timeline, calendar, entry detail, reports, notifications, portfolio dashboard (run 2026-12-26 on the published build against the previously published one, with invented data and no network: 48 before/after pairs, no page error, the text of every page unchanged, page height within 2 px; the remaining pixel differences are the type and radius snaps of PR C)
- [x] Update `openspec/specs/frontend-design-system` token lists if D3 / D4 added tokens (the deltas are in this change's `specs/frontend-design-system/spec.md`: the type and radius token lists, and the reason rule)
