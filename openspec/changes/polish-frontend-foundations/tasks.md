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
- [ ] Manual check with the OS setting on: sheet open / close, toast, sidebar collapse, calendar day change, recon flow advance, a skeleton and a spinner

## 3. Token conformance, exact matches (PR B)

- [ ] Replace exact-match `font-size` and `border-radius` literals with tokens (design D2 table); drop the mismatched `var(…, fallback)` fallbacks
- [ ] Add `src/app/theme/_breakpoints.scss`; move the 8 `max-width: 760px` / `759px` sites to the `phone` mixin; review the Bootstrap-era boundaries (design D5)
- [ ] Add `--z-sheet`, `--z-picker`, `--z-toast` and use them at the 9 overlay sites (design D6)
- [ ] Add `src/app/theme/token-conformance.spec.ts` with a shrinking allowlist for `font-size`, `border-radius`, phone boundary and overlay `z-index`
- [ ] `npm test` and `npm run build`; confirm no `anyComponentStyle` budget warning is new

## 4. Token conformance, non-matching values (PR C, after rulings)

- [ ] Owner rulings on design D3 (type steps) and D4 (radii); record them in `design.md`
- [ ] Add the agreed tokens; snap the clusters; shrink the allowlist
- [ ] Rendered check at 1440, 1024, 768 and 390, light and dark: accounting timeline, calendar, entry detail, reports, notifications, portfolio dashboard
- [ ] Update `openspec/specs/frontend-design-system` token lists if D3 / D4 added tokens
