## MODIFIED Requirements

### Requirement: Typography stack and tokens

The frontend SHALL use the system font stack defined in handoff (`-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, …`) with Traditional Chinese faces named after the Latin system faces and before the generic family, and SHALL define `--fs-display`, `--fs-value`, `--fs-h2`, `--fs-h3`, `--fs-card-title`, `--fs-body`, `--fs-sm`, `--fs-label`, `--fs-micro` per the handoff scale. Numeric values MUST use `font-variant-numeric: tabular-nums`.

#### Scenario: Numeric values render tabular
- **WHEN** a KPI value, transaction amount, or chart axis label is rendered
- **THEN** it inherits `font-variant-numeric: tabular-nums` via a `.value`, `.tl-amt`, or equivalent class

#### Scenario: Han text has a Traditional Chinese face
- **WHEN** `--font-sans` is read from `styles.scss`
- **THEN** it SHALL contain `"PingFang TC"`, `"Noto Sans TC"` and `"Microsoft JhengHei"`, placed after `Roboto` and before `sans-serif`

## ADDED Requirements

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

A `font-size` or `border-radius` declaration whose value equals a design token SHALL use the token, and a `var()` fallback SHALL NOT disagree with its token. A scanning spec SHALL fail on any off-token `font-size` or `border-radius` literal outside an allowlist, and the allowlist SHALL only shrink.

#### Scenario: Exact match uses the token
- **WHEN** a stylesheet needs 12 px text
- **THEN** it SHALL declare `font-size: var(--fs-label)`

#### Scenario: New literal fails the scan
- **WHEN** a stylesheet outside the allowlist declares `font-size: 0.8rem`
- **THEN** the token conformance spec SHALL fail and name the file and line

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
