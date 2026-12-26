## Context

Counts below are `grep` results on `frontend/src` at `28a4262`. They locate the work; re-run them before starting. Re-run on `41d563ef` (2026-12-25): 12 `transition: all` declarations, 14 stylesheets with a transition or animation and no reduced-motion rule of their own, 12 with one; unchanged.

Re-run on `5a70fa47` (2026-12-25) for PR B; the counts are in the "As built (PR B)" notes under D2, D5 and D6.

Re-run on `14dc3894` (2026-12-25) for PR C, after the owner's rulings of the same day; the rulings and the counts are under D2, D3, D4 and D5.

## Decisions

### D1. Global reduced-motion rule shortens, it does not remove

```scss
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
```

`0.01ms` rather than `none`: code that waits on `transitionend` / `animationend` still gets its event. The 12 stylesheets that already carry their own rule keep it.

Loading indicators are the exception. A frozen spinner or skeleton reads as a hang, so `skel-shimmer`, PrimeNG `p-progressspinner` and the `busy` primitive must stay perceivable: either exempt them from the rule or give them a static "loading" presentation. `skeleton.scss` already has its own rule; check what it does and match it.

As built (PR A):

- The selector is `*:not(.p-progressspinner-spin):not(.p-progressspinner-circle), *::before, *::after`. PrimeNG's progress spinner is exempt and keeps turning: it has no still frame meant to be seen, and stopped it is a partial ring in the theme's first spinner colour.
- Skeletons hold still. `app-skeleton` keeps its own rule (shimmer off, placeholder blocks stay); the global rule does the same to `p-skeleton`.
- The busy spinner of `app-btn` and `[appBusy]` is a `pi-spin` icon, which primeicons already stops under this setting; the whole glyph stays centred in the disabled, `aria-busy` button.
- Route changes use view transitions, whose `::view-transition-group / old / new` pseudo-elements `*` does not match. A second rule in the same media block shortens them. It is a separate rule because a browser without view transitions drops a whole selector list that names one.
- The scan for `transition: all` also catches `transition-property: all` and a shorthand that names no property (which means `all`), in stylesheets, templates and component sources.

### D2. Exact-match replacements land first, as their own PR

These replacements do not change a computed value and need no visual review:

| Literal | Token |
|---|---|
| `0.75rem`, `12px` | `--fs-label` |
| `0.85rem` | `--fs-sm` |
| `0.7rem` | `--fs-micro` |
| `0.95rem` | `--fs-body` |
| `1.25rem` | `--fs-h2` |
| `1.15rem` | `--fs-h3` |
| `8px`, `0.5rem` | `--radius-sm` |
| `12px`, `0.75rem` | `--radius-md` |
| `16px` | `--radius-lg` |
| `20px` | `--radius-xl` |
| `999px` | `--radius-pill` |

`12px` equals `0.75rem` only at the default root size; the app does not change the root size. `1rem` is left alone: `--fs-card-title` is `1rem` but names a role, not a size.

`var(--fs-micro, 0.72rem)` (8 places) and `var(--radius-md, 0.75rem)` carry fallbacks that disagree with or duplicate the token; drop the fallbacks.

As built (PR B), counted on `5a70fa47`:

- 353 declarations in 78 files now use the token. Type size: `0.75rem` ×66 and `12px` ×34 → `--fs-label`, `0.85rem` ×50 → `--fs-sm`, `0.95rem` ×17 → `--fs-body`, `1.25rem` ×12 → `--fs-h2`, `1.15rem` ×11 → `--fs-h3`, `0.7rem` ×9 → `--fs-micro`. Radius: `12px` ×36 and `0.75rem` ×6 → `--radius-md`, `999px` ×34 → `--radius-pill`, `8px` ×20 and `0.5rem` ×5 → `--radius-sm`, `16px` ×15 → `--radius-lg`, `20px` ×3 → `--radius-xl`.
- Fallbacks dropped: 35. `var(--fs-label, 0.75rem)` ×11, `var(--fs-sm, 0.85rem)` ×9, `var(--fs-micro, 0.72rem)` ×8, `var(--radius-md, 0.75rem)` ×5, `var(--radius-lg, 16px)` and `var(--radius-lg, 1rem)` once each. The tokens are always set on `:root`, so a fallback never applied.
- 45 of the replacements cross units (`12px` type → a `rem` token; `0.5rem` / `0.75rem` radius → a `px` token). They are equal at the 16 px default root and differ only for a reader who changed the browser's default font size.
- `--fs-micro` is not one value. `accounting-layout.scss` sets it to `0.72rem` on its host, so under every accounting page `var(--fs-micro)` is `0.72rem`, and the eight `var(--fs-micro, 0.72rem)` sites already rendered that. The nine `0.7rem` literals replaced are outside that layout (shell, settings, portfolio). The one inside it (`look-section.scss`) stays a literal and is listed as an exception in the spec, because the token would make it `0.72rem`.
- Left as literals although they equal a token, because the table above does not name them: type `1rem` ×19 and `16px` ×12 (`--fs-card-title`, excluded above), `20px` ×3 (`--fs-h2`), `1.75rem` and `28px` (`--fs-display`), `2rem` and `32px` (`--fs-value`), each once; radius `24px 24px 0 0` ×2 (`--radius-sheet`). They are on the allowlist.
- `token-conformance.spec.ts` counts what is left per file and per value in `token-conformance.allowlist.json`: 476 type-size declarations in 80 files, 164 radius declarations in 62 files. A count may only go down.

Ruling (owner, 2026-12-25) on literals that equal a token: use the token only where the purpose is the token's purpose. A literal whose number is only a coincidence (an icon glyph size, a numeric display, a one-off) stays a literal, stays on the allowlist, and carries a written reason. The ruling covers the exact matches PR B left and every equal value that appears once D3 and D4 add tokens.

As built (PR C), counted on `14dc3894`:

- The 38 type literals PR B left (`1rem` ×19, `16px` ×12, `20px` ×3, `1.75rem`, `28px`, `2rem`, `32px`): 4 use the token now. The page title of the shell header (`28px`) and of the reward-rules page (`1.75rem`) are `--fs-display`; the portfolio dashboard's `.card-title` (`1rem`) and `.pending-title` (`16px`) are `--fs-card-title`. The other 34 stay: 13 are icon or glyph sizes, 7 are numeric displays, and 14 are text of another kind (a record's name, button text, a sheet / form / flow / phone page title, a section heading, a stepper label). No `20px` is a section title and no `2rem` / `32px` is a KPI number, so `--fs-h2` and `--fs-value` gained no use.
- Both `24px 24px 0 0` radii are the PrimeNG dialog docked as a bottom sheet on a phone; they are `var(--radius-sheet) var(--radius-sheet) 0 0`.
- The allowlist format carries the reason. A value that equals a token, or that belongs to a cluster snapped to one (D3 / D4), is listed as `{ "count": n, "reason": "…" }`; a one-off value outside the ramp stays a plain count. The spec fails on a listed value of the first kind without a reason, and on a type or radius token in `styles.scss` that the spec's table of exact literals does not name.

### D3. Type sizes that match no token (ruled 2026-12-25)

About 150 declarations cluster at 12.5–13 px (`0.78rem`, `0.8rem`, `0.8125rem`, `0.82rem`, `13px`), between `--fs-label` (12 px) and `--fs-sm` (13.6 px). About 60 more sit at 14–14.4 px (`0.875rem`, `0.88rem`, `0.9rem`, `14px`), between `--fs-sm` and `--fs-body` (15.2 px). `0.72rem` (61 uses) is 0.3 px above `--fs-micro`.

Note from PR B: under the accounting layout `--fs-micro` is already `0.72rem` (see D2, as built), and 59 of the 61 `0.72rem` literals are in accounting stylesheets (the other two are in `ui/`). Snapping those 59 to the token changes nothing while the override stands; what the ruling decides is whether the override stays, and with it the size of micro text on the accounting pages.

Recommendation: the ramp is missing two steps the pages already use. Add `--fs-xs: 0.8125rem` (13 px) and `--fs-md: 0.875rem` (14 px); snap the two clusters to them; snap `0.72rem` to `--fs-micro`. Largest shift is 0.4 px. The alternative, snapping everything to the existing 9 steps, moves ~150 declarations by up to 0.8 px and needs every dense list re-checked.

Rulings (owner, 2026-12-25):

1. Add the two steps, 13 px and 14 px: `--fs-xs: 0.8125rem` and `--fs-md: 0.875rem`. The 12.5–13 px cluster (`0.78rem`, `0.8rem`, `0.8125rem`, `0.82rem`, `13px`) snaps to `--fs-xs`, the 14–14.4 px cluster (`0.875rem`, `0.88rem`, `0.9rem`, `14px`) to `--fs-md`.
2. `--fs-micro` is `0.72rem` on every page. The `:root` token takes that value, the accounting layout's override goes, the `0.72rem` literals use the token, and so does the one `0.7rem` exception (`look-section.scss`).

As built (PR C), counted on `14dc3894`. Shifts are at a 16 px root; a plus sign is larger text.

| Literal | Token | New size | Shift | Declarations |
|---|---|---|---|---|
| `0.78rem` (12.48 px) | `--fs-xs` | 13 px | +0.52 px | 18 |
| `0.8rem` (12.8 px) | `--fs-xs` | 13 px | +0.2 px | 66 |
| `0.8125rem`, `13px` | `--fs-xs` | 13 px | none | 22, 37 |
| `0.82rem` (13.12 px) | `--fs-xs` | 13 px | −0.12 px | 12 |
| `0.875rem`, `14px` | `--fs-md` | 14 px | none | 20, 21 |
| `0.88rem` (14.08 px) | `--fs-md` | 14 px | −0.08 px | 9 |
| `0.9rem` (14.4 px) | `--fs-md` | 14 px | −0.4 px | 23 |
| `0.72rem` | `--fs-micro` | 11.52 px | none | 59 |
| `0.7rem` (11.2 px) | `--fs-micro` | 11.52 px | +0.32 px | 1 |

- 288 declarations in 70 files (155 to `--fs-xs`, 73 to `--fs-md`, 60 to `--fs-micro`); 129 of them change size. With the 4 equal literals of D2 the PR touches 292 type declarations.
- The largest shift is 0.52 px, not the 0.4 px the recommendation named: `0.78rem` is 12.48 px, half a pixel under the new step. It is 18 declarations: retry and clear-filter buttons, form hints and foot notes, mostly on the accounting pages.
- 58 `13px` / `14px` declarations now read a `rem` token. They are equal at the 16 px default root and differ only for a reader who changed the browser's default font size, as in PR B.
- `--fs-micro`: the token moves from `0.7rem` to `0.72rem` and nothing sets it again. Micro text on the accounting pages keeps its size. Outside them it grows by 0.32 px: 15 declarations (the tab-bar and sidebar captions, notification tags, portfolio badges and notes, a settings preview) and four shared primitives wherever they render outside the accounting layout (`tag`, `reward-state-tag`, `cap-bar`, the picker hint).
- Not snapped, by the ruling of D2: 5 cluster-valued declarations and 2 `0.72rem` ones size an icon glyph, not text (the icon inside `app-btn`, the timeline's search and filter buttons, two chevrons and a warning icon; a caret and a lock). They keep their literals, each with its reason.
- Left alone because no ruling names them: `0.84rem` ×4, `0.86rem` ×3, `0.74rem` ×3, `0.76rem`, `0.68rem` ×2, `0.6875rem` ×5 and `11px` ×10 (under `--fs-micro`), `0.9375rem` ×6 and `15px` ×9 (beside `--fs-body`), `1.125rem` ×5 and `18px` ×3 (beside `--fs-h3`), and the display sizes above 16 px. They stay literals on the allowlist: 143 declarations.

### D4. Radii that match no token (ruled 2026-12-25)

`10px` (35 uses) is a de-facto control radius. Recommendation: add `--radius-ctl: 10px`; fold `9px` and `11px` into it; fold `14px` and `18px` into `--radius-lg`; leave `2px`–`6px` (bars, tags, focus rings) and `50%` on the allowlist.

Ruling (owner, 2026-12-25): as drafted.

As built (PR C), counted on `14dc3894`:

| Literal | Token | New radius | Shift | Declarations |
|---|---|---|---|---|
| `10px` | `--radius-ctl` | 10 px | none | 30 |
| `9px` | `--radius-ctl` | 10 px | +1 px | 3 |
| `11px` | `--radius-ctl` | 10 px | −1 px | 4 |
| `14px` | `--radius-lg` | 16 px | +2 px | 12 |
| `18px`, `0 0 18px 18px` | `--radius-lg` | 16 px | −2 px | 7, 1 |

- 57 declarations in 30 files (37 to `--radius-ctl`, 20 to `--radius-lg`); 27 change. With the two sheet radii of D2 the PR touches 59 radius declarations.
- +2 px (`14px`): the e-invoice card on the entry detail and in the notification flow, the unlinked e-invoice row, the logo drop zone of the account settings, the phone month stepper of the reports page, the reconciliation flow's comparison table, answer buttons, check mark and end buttons, the realized-P&L detail panel, the toast, the banner.
- −2 px (`18px`): the report cards on a phone, the notification cards (pane card, list card, tracking block, empty state), the unmatched e-invoice group, the reconciliation flow card and its two-pane footer.
- ±1 px: the e-invoice menu button, the custom report's chart toggle and the phone report tabs (`9px`); the calendar's search box and filter button, a compact calendar day cell, the entry drawer's foot buttons (`11px`).
- Not folded, by the ruling of D2: a `--radius-ctl` use is a control. Six `10px`, two `9px` and one `11px` radius are not: cards and surfaces (the inbox card and its fold, the reprice card, the e-invoice item list), icon tiles (split folder, cash row, file chip), and two shapes whose radius is half their height (the 18 px count badge, the 22 px compact day number). At 10 px the day number would stop being a circle. They keep their literals, each with its reason.
- `19px` (the 64 px look tile), `7px` (the segmented toggle's buttons: its 10 px track less the 3 px padding) and `0.4rem` stay literals with `2px`–`6px` and `50%`: 96 declarations.

### D5. One phone boundary

`PHONE_QUERY` in `layout-mode.service.ts` is `(max-width: 759.98px)`; the shell spec docks at ≥ 760 px. SCSS cannot read a custom property in a media query, so add `src/app/theme/_breakpoints.scss` with `phone` (`max-width: 759.98px`) and `wide` (`min-width: 760px`) mixins and a `$panes: 1024px` value.

- `max-width: 760px` (5 sites in 5 files) and `759px` (3 sites in 2 files) become the `phone` mixin. At exactly 760 px this flips the `760px` rules from phone to wide, which is what the layout guard already does.
- `767.98px` / `768px` / `576px` / `991.98px` / `960px` in `styles.scss`, `app.scss` and `account-detail.scss` look like Bootstrap-era boundaries. Review each: fold into `phone` where the rule is a phone rule, otherwise keep and allowlist with a one-line reason.

Ruling (owner, 2026-12-25): the Bootstrap-era boundaries are kept. None is folded into `phone` and none is removed in this change; the seven sites stay on the width allowlist with their reasons (PR C changes nothing here).
- Content-driven boundaries (`390px`, `480px`, `640px`, `1023.98px`) stay.

As built (PR B):

- The partial has `$phone-max: 759.98px`, `$wide-min: 760px`, `$panes: 1024px` and the two mixins. The spec compares them with `PHONE_QUERY` and `PANES_QUERY`.
- Eight sites in seven files use `phone` now. `760px` → `759.98px` (`item-list.scss`, `import.scss`, `cathay-status-card.scss`, `futures-status-card.scss`, `ui/timeline/timeline.scss`): these rules no longer apply at a width of exactly 760 px (and up to 760 from 759.98). `759px` → `759.98px` (`accounting/filters.scss`, `futures-detail.scss` ×2): these phone rules now also apply above 759 and up to 759.98 px, which only a fractional viewport width reaches; before, the guard called such a width a phone and these three rules did not.
- The 38 `max-width: 759.98px` and the `min-width: 760px` queries already written with the right value stay as they are; the spec accepts those two spellings and the `1023.98px` / `1024px` pair, and nothing else without a listed reason.
- Bootstrap-era boundaries, reviewed, none folded. Folding `768px` or `767.98px` into `phone` changes what a 760–768 px wide screen shows (a 768 px tablet in portrait is one), so it is a rendered change and belongs with the 768 check of section 4:
  - `styles.scss` `max-width: 768px`: PrimeNG dialogs dock to the bottom edge. In use (six components open a `p-dialog`). A phone rule; fold with a rendered check.
  - `account-detail.scss` `max-width: 767.98px`: the portfolio account header stacks. In use. A phone rule; fold with a rendered check.
  - `styles.scss` `max-width: 767.98px` (`.ui-kpi-grid`), `max-width: 576px` (`.hub-modern-list`), `app.scss` `max-width: 576px` (`.sub-text`) and `max-width: 991.98px` (`.hub-main-content`, `.hub-top-header`, `.hub-page-container`): no template or component carries these classes any more. Candidates for removal, not for folding.
  - `styles.scss` `max-width: 960px`: PrimeNG's stacked-table boundary. Not a phone rule; stays. No table uses the stacked layout today (the two `p-table`s scroll), so it is a candidate for removal as well.
- Content-driven boundaries found: `390px`, `479.98px`, `480px`, `640px`, one site each. They stay, listed with a reason.

### D6. Layer scale names today's values

```
--z-sheet: 1100;   /* sheets, sticky page header, filter popovers */
--z-picker: 1200;  /* pickers opened from a sheet */
--z-toast: 10000;  /* toast outlet */
```

Values do not change. `1000`–`1002` and `990` (sidebar / mobile nav) get names if a read shows they are one layer; local stacking (`1`–`30`) stays literal.

As built (PR B):

- Nine sites in eight stylesheets: `--z-sheet` ×6 (`accounting/sheet.scss`, `rules-section.scss`, `notifications.scss`, `page-header.scss`, `filter-bar.scss` ×2), `--z-picker` ×2 (`account-picker.scss`, `ui/picker/picker.scss`), `--z-toast` ×1 (`toast-outlet.scss`).
- `990`–`1002` are not one layer, so they keep their literals and are listed with a reason: the navigation at `1000` (sidebar, tab bar, a legacy bottom shell in `app.scss`), the accounting right-hand sheet's backdrop and the phone entry form at `1001`, that sheet at `1002`, a legacy top header at `990`.
- Six PrimeNG overlays pass `baseZIndex: 1200` from a template or a component (`account-detail`, `realized-pnl`, `dividend-list`, `transaction-list`). That is a number handed to PrimeNG, not a `z-index` declaration, so it cannot read the token and the spec does not scan it.
- The spec treats a `z-index` above 99 as an overlay layer: it is one of the three tokens or it is listed.

### D7. Document title and theme colour

- Title: `HomeHub`, matching `apple-mobile-web-app-title`. No route sets a title today; per-route titles are out of scope.
- Manifest: `theme_color` and `background_color` take the light `--app-bg` (`#f1f3f6`); the manifest cannot follow the in-app theme switch.
- `index.html`: the existing pre-paint script also sets `<meta name="theme-color">` to `#f1f3f6` or `#0f1218` for the resolved theme, and `AppearanceService` updates it on change. `theme/document-meta.spec.ts` asserts both literals equal the `--app-bg` values in `styles.scss`.
- Manifest `start_url` and `scope`: `./`, which resolves under `/hub/` because the manifest is linked relative to the base href.
  **Checked on the deployment (2026-12-25):** `/hub` redirects to `/hub/`, and `/hub/manifest.json` is the app's manifest, but the origin's root path `/` is served by a different application and is not redirected to `/hub/`. So today's `start_url: "/"` launches an installed app into that other application, and `scope: "/"` treats the whole origin as part of this app. This is a fix, not a tidy-up; both become `./`.
  The manifest has no `id`, so the app's identity is its start URL and changes with it: a browser that installed the app from the old manifest keeps the old one until the app is removed and installed again. The shortcut URL (`accounting/entry`) is relative already and stays inside the new scope.

### D8. CJK faces

```
--font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang TC",
  "Noto Sans TC", "Microsoft JhengHei", Helvetica, Arial, sans-serif, …emoji faces;
```

Latin faces stay first so digits and Latin text do not change. No web font is loaded.

## Risks

- D1 can freeze a loading indicator; covered by the exception and a spec.
- D5 changes behaviour at exactly 760 px wide for 5 files, and between 759 and 759.98 px wide for 2 files (3 sites).
- D3 / D4 change pixels: type by up to 0.52 px, radii by 1 or 2 px (tables under D3 and D4). They were held for the rulings of 2026-12-25 and still need the rendered check at 1440, 1024, 768 and 390 in both themes.
- D3 moves text inside boxes of a fixed height by a fraction of a pixel (36–52 px buttons and rows, the 28 px `kbd` and step number). Rows without a fixed height change height with their text: a `0.9rem` line at `line-height: 1.5` is 0.6 px shorter, a `0.78rem` one 0.78 px taller, which adds up over a long list or table (the report tables, the accounting timeline's notes).
- D4 gives a 14 px inner surface and its 18 px card the same 16 px radius (the reconciliation flow's comparison table inside the flow card).
