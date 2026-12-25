## Context

Counts below are `grep` results on `frontend/src` at `28a4262`. They locate the work; re-run them before starting. Re-run on `41d563ef` (2026-12-25): 12 `transition: all` declarations, 14 stylesheets with a transition or animation and no reduced-motion rule of their own, 12 with one; unchanged.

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

### D3. OWNER RULING NEEDED — type sizes that match no token

About 150 declarations cluster at 12.5–13 px (`0.78rem`, `0.8rem`, `0.8125rem`, `0.82rem`, `13px`), between `--fs-label` (12 px) and `--fs-sm` (13.6 px). About 60 more sit at 14–14.4 px (`0.875rem`, `0.88rem`, `0.9rem`, `14px`), between `--fs-sm` and `--fs-body` (15.2 px). `0.72rem` (61 uses) is 0.3 px above `--fs-micro`.

Recommendation: the ramp is missing two steps the pages already use. Add `--fs-xs: 0.8125rem` (13 px) and `--fs-md: 0.875rem` (14 px); snap the two clusters to them; snap `0.72rem` to `--fs-micro`. Largest shift is 0.4 px. The alternative, snapping everything to the existing 9 steps, moves ~150 declarations by up to 0.8 px and needs every dense list re-checked.

### D4. OWNER RULING NEEDED — radii that match no token

`10px` (35 uses) is a de-facto control radius. Recommendation: add `--radius-ctl: 10px`; fold `9px` and `11px` into it; fold `14px` and `18px` into `--radius-lg`; leave `2px`–`6px` (bars, tags, focus rings) and `50%` on the allowlist.

### D5. One phone boundary

`PHONE_QUERY` in `layout-mode.service.ts` is `(max-width: 759.98px)`; the shell spec docks at ≥ 760 px. SCSS cannot read a custom property in a media query, so add `src/app/theme/_breakpoints.scss` with `phone` (`max-width: 759.98px`) and `wide` (`min-width: 760px`) mixins and a `$panes: 1024px` value.

- `max-width: 760px` (5 files) and `759px` (3 files) become the `phone` mixin. At exactly 760 px this flips those rules from phone to wide, which is what the layout guard already does.
- `767.98px` / `768px` / `576px` / `991.98px` / `960px` in `styles.scss`, `app.scss` and `account-detail.scss` look like Bootstrap-era boundaries. Review each: fold into `phone` where the rule is a phone rule, otherwise keep and allowlist with a one-line reason.
- Content-driven boundaries (`390px`, `480px`, `640px`, `1023.98px`) stay.

### D6. Layer scale names today's values

```
--z-sheet: 1100;   /* sheets, sticky page header, filter popovers */
--z-picker: 1200;  /* pickers opened from a sheet */
--z-toast: 10000;  /* toast outlet */
```

Values do not change. `1000`–`1002` and `990` (sidebar / mobile nav) get names if a read shows they are one layer; local stacking (`1`–`30`) stays literal.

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
- D5 changes behaviour at exactly 760 px wide for 5 files.
- D3 / D4 change pixels; they are held for rulings and a rendered check at 1440, 1024, 768 and 390 in both themes.
