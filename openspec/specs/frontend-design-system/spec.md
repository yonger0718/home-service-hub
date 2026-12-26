# frontend-design-system Specification

## Purpose
TBD - created by archiving change redesign-dashboard-handoff. Update Purpose after archive.

## Requirements

### Requirement: Design tokens lifted from handoff verbatim

The frontend SHALL define all colour, typography, spacing, radius, elevation, and motion tokens by lifting `design_handoff_dashboard/design_refs/colors_and_type.css` into `frontend/src/styles.scss` verbatim, preserving CSS custom property names (`--app-*`, `--c-*`, `--fs-*`, `--space-*`, `--radius-*`, `--ease-*`, `--dur-*`). Deprecated slate trend values previously in `styles.scss` MUST be removed. An owner ruling recorded in a change SHALL win over a handoff value.

#### Scenario: Light tokens match handoff
- **WHEN** the application loads in light mode
- **THEN** `getComputedStyle(documentElement).getPropertyValue('--app-bg')` returns `#f1f3f6`
- **AND** `--app-primary` returns `#533afd`
- **AND** `--c-red` returns `#e5484d` and `--c-green` returns `#1f9d6b`

#### Scenario: Dark tokens override on dark mode
- **WHEN** the root element has class `app-dark-mode`
- **THEN** `--app-bg`, `--app-surface`, `--app-text`, and other `--app-*` tokens resolve to their dark-block values from `colors_and_type.css`

#### Scenario: No deprecated slate trend values remain
- **WHEN** searching `frontend/src/styles.scss` for the deprecated slate values (`#5f7f98`, `#7b87a8`) as trend tokens
- **THEN** they appear only as `--app-success`/`--app-warning` non-trend status colours, NOT as `--app-trend-positive`/`--app-trend-negative`

#### Scenario: A ruled value departs from the handoff
- **WHEN** `--fs-micro` is read from `styles.scss`
- **THEN** it SHALL be `0.72rem`, the ruled value, not the `0.7rem` of `colors_and_type.css`

#### Scenario: Added tokens are the app's own
- **WHEN** `--fs-xs`, `--fs-md`, `--radius-ctl` or a `--z-*` layer is read from `styles.scss`
- **THEN** it SHALL be defined there although `colors_and_type.css` does not name it

### Requirement: Gain/loss colour convention resolved via root attribute

The frontend SHALL resolve `--app-trend-positive` and `--app-trend-negative` from a `data-gainloss` attribute on the root element. `data-gainloss="asian"` MUST map positive to `--c-red` and negative to `--c-green`. `data-gainloss="western"` MUST swap them. No component CSS may hard-code red/green for gain/loss state.

#### Scenario: Asian convention (default)
- **WHEN** the root element has `data-gainloss="asian"`
- **THEN** `--app-trend-positive` resolves to the red base and `--app-trend-negative` to the green base

#### Scenario: Western convention
- **WHEN** the root element has `data-gainloss="western"`
- **THEN** `--app-trend-positive` resolves to the green base and `--app-trend-negative` to the red base

#### Scenario: Single attribute flip recolours app
- **WHEN** `data-gainloss` flips from `asian` to `western`
- **THEN** every element using `var(--app-trend-positive)` or `var(--app-trend-negative)` repaints with the swapped colour without per-component code changes

### Requirement: Typography stack and tokens

The frontend SHALL use the system font stack defined in handoff (`-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, …`) with Traditional Chinese faces named after the Latin system faces and before the generic family, and SHALL define `--fs-display`, `--fs-value`, `--fs-h2`, `--fs-h3`, `--fs-card-title`, `--fs-body`, `--fs-md`, `--fs-sm`, `--fs-xs`, `--fs-label`, `--fs-micro`, each with one value on every page. Numeric values MUST use `font-variant-numeric: tabular-nums`.

#### Scenario: Numeric values render tabular
- **WHEN** a KPI value, transaction amount, or chart axis label is rendered
- **THEN** it inherits `font-variant-numeric: tabular-nums` via a `.value`, `.tl-amt`, or equivalent class

#### Scenario: Han text has a Traditional Chinese face
- **WHEN** `--font-sans` is read from `styles.scss`
- **THEN** it SHALL contain `"PingFang TC"`, `"Noto Sans TC"` and `"Microsoft JhengHei"`, placed after `Roboto` and before `sans-serif`

#### Scenario: The ramp has a 13 px and a 14 px step
- **WHEN** the type tokens are read from `styles.scss`
- **THEN** `--fs-xs` SHALL be `0.8125rem` and `--fs-md` SHALL be `0.875rem`

#### Scenario: Micro text is one size
- **WHEN** a caption is rendered on an accounting page and on a portfolio page
- **THEN** both SHALL take `--fs-micro` at `0.72rem`, and no stylesheet other than `styles.scss` SHALL set a type token

### Requirement: Spacing, radius, elevation, motion tokens

The frontend SHALL define spacing (`--space-1` through `--space-8`), radius (`--radius-sm/ctl/md/lg/xl/sheet/pill`), elevation (`--app-card-shadow`, `--app-raised-shadow`, `--app-inset-line`), and motion (`--ease-ios`, `--ease-standard`, `--dur-fast`, `--dur-base`) tokens per `colors_and_type.css`. `--radius-ctl` (10 px) is the app's own addition to that scale: the radius of controls (buttons, inputs, chips, segmented tracks).

#### Scenario: Cards use card shadow + inset line
- **WHEN** a `.bento` or card surface renders
- **THEN** its computed `box-shadow` includes both `--app-card-shadow` and an `inset 0 1px 0 var(--app-inset-line)` top highlight

#### Scenario: A control takes the control radius
- **WHEN** a button, an input or a chip needs a 10 px radius
- **THEN** it SHALL declare `border-radius: var(--radius-ctl)`

### Requirement: Uniform amount formatting

Every money amount on screen SHALL be rendered by one formatter (`formatMoney`): TWD and JPY in whole units, every other currency with two decimals, rounding half away from zero. The same value SHALL render identically on every page that shows it.

#### Scenario: Scope of the formatter
- **WHEN** a screen shows totals, KPI or summary values, row amounts, profit and loss, fees and taxes, cash balances or TWD ledger totals
- **THEN** each SHALL come from `formatMoney`, while prices, per-share values, the `nativeAmount` pipe output and the ledger's foreign-currency row display (`¥5,390` with its rate) keep their own precision

#### Scenario: Large TWD total
- **WHEN** the portfolio market value is 3,021,869.34 TWD
- **THEN** the 總市值 card and the holdings group header SHALL show `$3,021,869`, and the hero total and its composition legend (under the label 總資產 · TWD) SHALL show `3,021,869`

#### Scenario: Profit keeps sign, loses decimals
- **WHEN** a holding's estimated PnL is 292,227.2 TWD
- **THEN** the holdings row SHALL show `+$292,227`

#### Scenario: Foreign amount keeps decimals
- **WHEN** a US holding's native PnL is 1,326 USD
- **THEN** the row SHALL show `+1,326.00 USD`

#### Scenario: Yen is whole units
- **WHEN** the formatter receives 5,390.4 JPY
- **THEN** it SHALL return `5,390 JPY`

#### Scenario: Same figure on two pages
- **WHEN** realized PnL for all periods is 35,205 TWD
- **THEN** the 交易紀錄 summary card and the 已實現損益 summary card SHALL both show `+$35,205`

#### Scenario: Rounding half away from zero
- **WHEN** the formatter receives 448.5 TWD and −4,076.5 TWD as changes
- **THEN** it SHALL return `+$449` and `−$4,077`

### Requirement: Currency marker and sign

A TWD amount SHALL carry the `$` prefix unless the element's own label or column header already names TWD; other currencies SHALL render as value, space, ISO code. A leading sign (`+` or U+2212 `−`) SHALL appear only on changes, profit and loss and ledger entries; other negative amounts keep `−` alone.

#### Scenario: Label already names TWD
- **GIVEN** the hero label reads 總資產 · TWD
- **WHEN** the hero total is 3,021,869.34
- **THEN** it SHALL show `3,021,869` while the 總市值 card shows `$3,021,869`

#### Scenario: Plain negative amount
- **WHEN** a cash balance is −4,076 TWD outside a change context
- **THEN** it SHALL show `−$4,076` with no `+` counterpart on positive balances

### Requirement: Uniform percent formatting

Percentages SHALL be rendered by one function (`formatPct`): one decimal below 100 in magnitude, none at or above, rounded half away from zero, with a `%` suffix; a leading `+` / `−` (U+2212) only with `sign: 'change'`. A ratio-type share (fees as a share of turnover, 佔成交額) SHALL pass `digits: 2` and keep two decimals.

#### Scenario: Percent precision
- **WHEN** `formatPct` receives 12.345 and 123.4
- **THEN** it SHALL return `12.3%` and `123%`

#### Scenario: Fee share keeps two decimals
- **WHEN** the 手續費＋交易稅 card footnote renders a fee share of 0.27 % of turnover
- **THEN** it SHALL read `佔成交額 0.27%`

#### Scenario: Percent change keeps its sign
- **WHEN** `formatPct` receives −2.35 as a change
- **THEN** it SHALL return `−2.4%`

### Requirement: Gain and loss colours only for gains and losses

`--app-trend-*` colours SHALL be used only for values that are a gain or a loss. The 賣出成本費用 summary value SHALL use `--app-text`; row-level fees and taxes (手續費, 交易稅) SHALL use `--app-text-muted`.

#### Scenario: Selling costs are neutral
- **WHEN** the 已實現損益 summary shows 賣出成本費用 of 1,249
- **THEN** the value SHALL use `--app-text`, not the trend colour

#### Scenario: Transaction fees
- **WHEN** a 交易紀錄 row shows 手續費 31 and 交易稅 110
- **THEN** both SHALL use `--app-text-muted`, not the trend colour

### Requirement: Logo legible in both themes

The sidebar logo lockup SHALL keep its wordmark at 4.5:1 contrast or more against the sidebar background in light and dark mode.

#### Scenario: Dark sidebar
- **GIVEN** dark mode is on
- **WHEN** the expanded sidebar renders
- **THEN** the words Home Hub and 家庭服務中樞 SHALL be visible against the sidebar background

### Requirement: Reduced motion floor

`styles.scss` SHALL carry one global `prefers-reduced-motion: reduce` rule that reduces every transition and animation to an imperceptible duration and a single iteration, so a stylesheet without its own rule is still covered. No content SHALL be hidden or left mid-transition under the rule. Loading indicators (skeleton, spinner, busy) SHALL remain perceivable as loading. No stylesheet SHALL declare `transition: all`.

#### Scenario: Stylesheet without its own rule
- **GIVEN** the OS asks for reduced motion
- **WHEN** a bento tile is hovered or a segmented toggle changes
- **THEN** the end state SHALL apply without a visible transition

#### Scenario: Transition events still fire
- **GIVEN** the OS asks for reduced motion
- **WHEN** a sheet closes
- **THEN** the sheet SHALL leave the page as it does with motion on

#### Scenario: Loading stays perceivable
- **GIVEN** the OS asks for reduced motion
- **WHEN** a list is loading
- **THEN** its skeleton or spinner SHALL still read as loading

#### Scenario: No transition: all
- **WHEN** the stylesheets under `src/` are scanned
- **THEN** none SHALL contain `transition: all`

### Requirement: Token conformance for type size and radius

A `font-size` or `border-radius` declaration whose value equals a design token SHALL use the token where its purpose is the token's purpose, and a `var()` fallback SHALL NOT disagree with its token. A scanning spec SHALL fail on any off-token literal outside an allowlist, and the allowlist SHALL only shrink. Every listed literal that equals a token, or belongs to a cluster snapped to one, SHALL carry a written reason why the token does not apply.

#### Scenario: Exact match uses the token
- **WHEN** a stylesheet needs 12 px text
- **THEN** it SHALL declare `font-size: var(--fs-label)`

#### Scenario: New literal fails the scan
- **WHEN** a stylesheet outside the allowlist declares `font-size: 0.8rem`
- **THEN** the token conformance spec SHALL fail and name the file and line

#### Scenario: A coincidence keeps its literal, with a reason
- **GIVEN** an icon glyph sized `16px`, which equals `--fs-card-title` and is not a card title
- **WHEN** the allowlist is read
- **THEN** the literal SHALL be listed with its count and a reason, and SHALL NOT use the token

#### Scenario: Equal literal listed without a reason
- **WHEN** the allowlist lists `font-size: 1rem` or `border-radius: 10px` for a file with no reason
- **THEN** the token conformance spec SHALL fail and name the file, the value and the token

#### Scenario: Near-token text uses the step
- **WHEN** a stylesheet needs secondary text of about 13 px or body text of about 14 px
- **THEN** it SHALL declare `var(--fs-xs)` or `var(--fs-md)`, not `0.8rem` or `0.9rem`

### Requirement: One phone boundary

Stylesheets SHALL express the phone / wide boundary through one shared definition that equals `PHONE_QUERY` in `layout-mode.service.ts` (`max-width: 759.98px`; wide is `min-width: 760px`). No stylesheet SHALL write the boundary as `760px` or `759px` in a `max-width` query.

#### Scenario: Exactly 760 px wide
- **WHEN** the viewport is 760 px wide
- **THEN** every stylesheet rule and the layout guard SHALL treat it as wide

### Requirement: Named layer scale

Overlay layers SHALL take their `z-index` from named tokens (`--z-sheet`, `--z-picker`, `--z-toast`), ordered sheet < picker < toast. A picker opened from a sheet SHALL render above it and a toast SHALL render above both.

#### Scenario: Toast over an open picker
- **GIVEN** a sheet with an open picker
- **WHEN** a toast is shown
- **THEN** the toast SHALL render above the picker and the sheet
