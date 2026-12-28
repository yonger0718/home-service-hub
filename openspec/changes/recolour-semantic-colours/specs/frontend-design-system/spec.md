## MODIFIED Requirements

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
- **THEN** they appear only as the chart colour `--app-series-6` and the mark colour `--app-slate`, NOT as `--app-trend-positive`/`--app-trend-negative`

#### Scenario: A ruled value departs from the handoff
- **WHEN** `--fs-micro` is read from `styles.scss`
- **THEN** it SHALL be `0.72rem`, the ruled value, not the `0.7rem` of `colors_and_type.css`

#### Scenario: Added tokens are the app's own
- **WHEN** `--fs-xs`, `--fs-md`, `--radius-ctl` or a `--z-*` layer is read from `styles.scss`
- **THEN** it SHALL be defined there although `colors_and_type.css` does not name it

#### Scenario: Semantic colours are a ruled value
- **WHEN** `--app-danger`, `--app-success`, `--app-warning` or `--app-dividend` is read from `styles.scss`
- **THEN** it SHALL be the value of 「Semantic colour tokens」, not the muted value of `colors_and_type.css`

## ADDED Requirements

### Requirement: Semantic colour tokens

Each of the four semantic roles SHALL have one ink, used for text, icons, borders and solid fills, and one soft fill that is the same colour at 12 % (light) or 16 % (dark). Inks: `--app-danger` `#a21774` / `#fd73c5`, `--app-success` `#0d6b82` / `#58c7e7`, `--app-warning` `#694902` / `#fdcc5b`, `--app-dividend` `#824aa7` / `#cc92f5` (light / dark). Soft fills: `--app-state-<role>-bg`. There SHALL be one warning colour; no `--app-banner-warn` token.

#### Scenario: Ink and soft fill of a role
- **WHEN** `--app-warning` and `--app-state-warning-bg` are read in the dark theme
- **THEN** they SHALL be `#fdcc5b` and `rgba(253, 204, 91, 0.16)`

#### Scenario: One warning colour
- **WHEN** the stylesheets are searched for `--app-banner-warn`
- **THEN** there SHALL be no match

### Requirement: Semantic colours are legible

In both themes each semantic ink SHALL have a contrast of at least 4.5:1 on `--app-surface`, on `--app-surface-soft` and on `--app-bg`, both bare and on its own soft fill over each of them. Text on a solid fill of an ink SHALL be `--app-on-state` (the count pill: `--app-count-ink`), which SHALL have at least 4.5:1 on each ink.

#### Scenario: Small text on its soft fill
- **WHEN** a 已逾期 pill renders on a past calendar day in the light theme
- **THEN** its text (`--app-danger` on `--app-state-danger-bg` over `--app-surface-soft`) SHALL have at least 4.5:1

#### Scenario: Text on a solid fill
- **WHEN** the 確定刪除 button renders in the dark theme
- **THEN** its fill SHALL be `--app-danger` and its text `--app-on-state`

### Requirement: Semantic colours differ from the market colours

In both themes each semantic ink SHALL be at least 10 (CIEDE2000) from `--c-red`, `--c-red-ink`, `--c-green` and `--c-green-ink`, with normal vision and with both colours passed through a simulation of deuteranopia and of protanopia (Machado 2009, full severity). This holds for both gain / loss settings, because both market colours are checked.

#### Scenario: Dark amber against the market green
- **WHEN** `--app-warning` and `--c-green` of the dark theme are compared under simulated protanopia
- **THEN** their difference SHALL be at least 10

### Requirement: State marks use the semantic colours

A mark that states a condition SHALL use a semantic colour: danger for overdue, expired, failed, error, delete and over budget, and for the notification count and dots of overdue or failed work; success for done, settled, linked, saved and switched on; warning for near a limit, stale data and things to check.

#### Scenario: Overdue next to a rising price
- **GIVEN** the gain / loss setting is 紅漲綠跌
- **WHEN** an overdue notification row and a rising holding are on screen
- **THEN** the overdue text SHALL be `--app-danger` and the holding's change `--app-trend-positive`, two different colours

#### Scenario: Status pill inside the ledger
- **WHEN** a 已逾期 pill renders on the accounts page with 支出收入顏色 set to 綠 / 紅
- **THEN** it SHALL be `--app-danger` on `--app-state-danger-bg`, the same as with 紅 / 綠

### Requirement: Market colours are for market moves and amounts

`--c-red` / `--c-green` and their ink, soft and pill-ink variants SHALL be used only for market moves (through `--app-trend-*`) and accounting amounts (through `--tone-*`). A chart fill that tells series apart SHALL NOT use a semantic ink.

#### Scenario: Asset bar segments
- **WHEN** the 總資產 bar renders 交割戶現金 and 期貨權益 segments
- **THEN** their fills SHALL be `--app-series-6` and `--app-slate`, not `--app-success` or `--app-warning`

#### Scenario: Component stylesheet names a market colour
- **WHEN** a component stylesheet outside the ledger layout names the market red or green (`--c-red`, `--c-green`, including their variants) other than as the fallback of a `--tone-*` token
- **THEN** the colour tests SHALL fail, except for the three amounts that name one of them on purpose: the category picker's chosen row, the entry form's 手續費 chip and the portfolio timeline's income amount

#### Scenario: Fee chip in the entry form
- **WHEN** the entry form shows the suggested fee 「＋ 國外交易手續費 −$17」 or an added fee 「手續費 −$5」
- **THEN** the chip SHALL be `--c-red-pill-ink` on `--c-red-soft`, the amount colour, not `--app-danger`

#### Scenario: Income amount in a portfolio timeline
- **WHEN** a timeline row's amount has the income variant
- **THEN** the amount SHALL be `--c-green`, not `--app-success`
