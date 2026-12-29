## Context

The visual rules were drafted as a list of do's and don'ts. Read against the specs and rulings already in force, four of them collide with something recorded. The owner ruled on each on 2026-12-29; an existing spec or ruling wins over the draft wherever they disagree (`frontend-design-system`: "An owner ruling recorded in a change SHALL win over a handoff value").

## Decisions

### D1. Radius: the existing components and rulings stand (ruled 2026-12-29)

The draft said `--radius-pill` is for tags, badges and segmented toggles only, and that buttons and inputs use `--radius-ctl`. The specs say otherwise in two places:

- `frontend-design-system` names `--radius-ctl` as the radius of "buttons, inputs, chips, segmented tracks". `SegToggle` is a `--radius-ctl` track with `7px` inner keys (10 px less its 3 px padding).
- `frontend-ui-primitives` gives `Tag` and `SideTag` `--radius-sm`.
- `polish-frontend-foundations` D4 keeps `2px` – `6px`, `7px` and `50%`, and the surfaces and icon tiles that carry a `10px` on purpose, on the radius allowlist.

Ruling: the components and the allowlist stand. `--radius-pill` is for pill-shaped badges and tags, switch and progress tracks and icon-only round buttons. Controls take `--radius-ctl`. The nested-radius rule (inner = outer − gap, nearest token) applies only where the nearest value is a `--radius-*` step: the smallest step is 8 px, so a 4 px result is not a reason to leave the scale.

Follow-up ruling (2026-12-29, after the audit): existing pill-shaped filter buttons and action buttons, `sub-nav` chips and the `stepper` radius belong to the handoff look and are not violations.

### D2. Spacing: tokens for blocks, the density tokens and control trims stay (ruled 2026-12-29)

`--space-*` has seven steps (4, 8, 12, 16, 20, 24, 32 px). `styles.scss` also defines density tokens (`--row-py`, `--key-gap`, `--dhead-py`, `--page-pad-y`, `--page-pad-b`) that change with the screen height. `frontend/src/app` holds about 75 uses of `var(--space-*)` and over 1,400 literal `padding`, `margin` and `gap` values, among them control trims under 8 px.

Ruling: the rule is that block, card and group spacing takes `--space-*` and that no new step is added. The density tokens, trims under 8 px and spacing fixed by a handoff design stay as they are. The audit lists the clear cases only: a block or group gap that equals a step and is written as a literal, an inner gap that is not smaller than the gap between groups, text against a card edge, empty space that does nothing. It does not list every literal.

### D3. One phone boundary; the check widths stay 1440 / 820 / 390 (ruled 2026-12-29)

The phone / wide boundary is the one in `One phone boundary`: below 760 px is a phone, 760 px and above is wide. 820 px is wide: the sheet layout (760 – 1023 px, rail sidebar), not a phone. The other two widths in the specs are not phone boundaries and are not changed: 1024 px (two panes) and 1280 px (the sidebar may be expanded).

The check widths stay 1440, 820 and 390. 1024 is not added.

### D4. Decoration: focus rings and marks, the active nav icon and owner colours are outside the rule (ruled 2026-12-29)

`frontend-ui-primitives` requires a focus ring drawn with `box-shadow` (`--app-focus-ring`); several tests pin a 0-blur `box-shadow` used as a selection outline or a side mark. `frontend-app-shell` fills the expanded sidebar's active icon square with `--app-primary`; `frontend-accounting-ledger` shows owner-chosen category and account colours.

Ruling: none of these is decoration under the rule. What the rule restricts is an elevation shadow that is not one of the three tokens, a gradient or a glow added for looks, and a coloured icon background that marks nothing. A functional colour ramp and a loading skeleton are not decoration either.

### D5. Audit rulings & Step 3 guardrails (ruled 2026-12-29)

The owner reviewed the read-only audit of `frontend/src/app` and `frontend/src/styles.scss` and ruled on each deferred group and fix condition. Fix work lands one PR per batch, batch 1 in two PRs, reviewed with real test runs before merge; when each batch may start is in the scheduling ruling at the end of this decision.

**Where screenshots go**

All verification, before/after and option screenshots are shown to the owner outside the repository and outside the pull request (a private page the author prepares), while the pull request lists pages, widths, themes and result only; for the calendar corner dots and `seg-toggle`, the two options are shown to the owner the same way and the change waits for the owner's pick.

**Tokens and layers**

- **A1 (fix):** Change light `--app-text-muted` from `#6b7280` to `#5f6673` (the value in `design_handoff_v3/README.md`) and add contrast assertions against `--app-surface`, `--app-bg` and `--app-surface-soft` in `contrast.spec.ts`.
- **A2 (fix):** Add a dedicated dark-theme text token for text sitting on `--app-primary-soft`. Do **not** adjust `--app-primary`.
- **A3 (fix):** Add `--z-nav: 1000` and shrink `Z_ALLOWLIST`.

**Handoff and allowlist**

- **B1, B2, B3, `logo-lockup`, `sub-nav` chips, `stepper` radius (keep):** Keep the handoff look; do not change.
- **B4 (fix):** In `recon-flow`, `einvoice-flow` and `einvoice-unmatched`, shrink inner nested surfaces to `--radius-sm` or replace them with dividers; before/after screenshots are shown to the owner.
- **B5 (partial):** Lower secondary text weights to `500`/`600`. Replace inline SVGs only where a matching PrimeIcon exists. Leave the `statement-detail` blank-circle placeholder untouched.
- **B6 (partial):** Do not redo the `item-list` form. Remove `networth-chart`, `corporate-actions-panel` and `shared/list-item` only after confirming there are zero references across the repository.
- **C1 (partial):** Empty `app.scss` and shrink the corresponding allowlists after confirming zero references. Leave the legacy breakpoints untouched.
- **C2 (keep):** Maintain the existing allowlists.

**Conditions on fixable items**

1. **Spacing:** Replace literals that exactly equal a `--space-*` step directly. For non-exact values (`10`, `14`, `18`, `28px`, etc.), before/after screenshots are shown to the owner; replace only if no visual shift is perceptible, otherwise keep and list them.
2. **PrimeNG → `app-*` (`realized-pnl`, `portfolio/accounts`):** Land as its own standalone PR with keyboard and interaction tests; do not mix with style changes.
3. **`report-math.ts` → `formatMoney` / `formatPct`:** Add unit tests proving outputs are identical except for `-0` / `-0.0%`.
4. **Calendar corner dots shape & `seg-toggle` inactive weight:** Show two screenshot options for each to the owner before changing; wait for the owner to pick.
5. **Remaining fixable items:** Proceed as proposed in the audit list.

**Batch order (1440 / 820 / 390 light and dark screenshots on invented seed data are shown to the owner per "Where screenshots go"; each PR lists pages, widths, themes and result only)**

1. Objective items first: contrast (A1, A2, `mobile-nav`, `settings`, low `opacity` on text), `tabular-nums`, hard-coded shadows and colour literals, misleading status copy (`accounting-settings.html:387-390`), `report-math.ts` unification with equivalence tests, and confirmed dead code (unused `item-list` dialog, `.rp-soon`).
2. Standalone PrimeNG → `app-*` PR with keyboard and interaction tests.
3. Visual styling, alignment, nested radii (B4) and spacing batch (B5 weights and PrimeIcon-matched inline SVGs; exact and non-exact spacing with before/after screenshots shown to the owner; calendar corner dots and `seg-toggle` inactive weight wait for the owner's pick from two screenshot options shown to the owner).
4. Dividends page batch (`dividend-list`), after the dividends page PR 3 merges.
5. Final cleanup PR (PR 6): A3 `--z-nav`, clearing `app.scss` and shrinking allowlists after zero-reference check, and removing `networth-chart`, `corporate-actions-panel` and `shared/list-item` after zero-reference check.

**Scheduling ruling (2026-12-29, evening; replaces "all fix work after the dividends page PR 3")**

- Batch 1 (objective items) may be written, reviewed and merged before the dividends page PR 3. It lands as two PRs: the shell and shared UI items first, the remaining objective items (status copy, `report-math.ts` with its equivalence tests, confirmed dead code, page-level contrast and `tabular-nums`) second, after the first has merged, because both touch `styles.scss`.
- Batch 2 and every later batch start only after the dividends page PR 3 has merged.
- A set of files is changed by one side at a time: a batch does not touch files that an open PR of another change is editing.
- Each PR is reviewed by a reviewer who runs the tests; the author's own test report does not count. Merging and deploying stay the owner's decision.

## Rules already covered elsewhere

The new requirements refer to these and do not restate them:

| Rule | Where it is held |
|---|---|
| Type sizes and radii are tokens; the allowlists only shrink | `Token conformance for type size and radius`, `token-conformance.spec.ts` |
| Tabular digits; one formatter for money and percent | `Typography stack and tokens`, `Uniform amount formatting`, `Uniform percent formatting` |
| Gain / loss colour only for gain and loss; semantic inks; 4.5:1 | `Gain and loss colours only for gains and losses`, `contrast.spec.ts` |
| No emoji as interface chrome | `Line icons for interface chrome`, `line-icons.spec.ts` |
| Motion | `Reduced motion floor`, `reduced-motion.spec.ts` |
| One phone boundary | `One phone boundary` |
| Invented data in the repository | `CLAUDE.md`, Public repository |

## Risks

- A judgement rule cannot be scanned, so it relies on review and the visual check. The check list is fixed so that the review is the same every time.
- The audit uses reading and scanning, not the browser. A finding that needs the browser to confirm is listed as such and is confirmed in the fix PR's visual check.
