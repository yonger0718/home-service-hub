## ADDED Requirements

### Requirement: Per-unit reward multiplier and spend rounding UI

The reward rule sheet SHALL render `unit_reward` (`每單位回饋`) and `spend_rounding` (`消費取整`) inputs only when `method` is `per_unit`, validate `unit_reward` as empty or a number greater than 0, and send `unit_reward: null` and `spend_rounding: 'keep'` for non-`per_unit` methods. `per_unit` labels and summaries SHALL prefix spend with the card's currency (`NT$` for `TWD`, else `currencySymbol`), keep `一單位` for defaults, and show `給 Y 單位` and `（消費<取整>）` when non-default.

#### Scenario: Per-unit fields appear only for per_unit
- **GIVEN** the reward rule sheet is open with `method` set to `percent`
- **WHEN** the user switches `method` to `per_unit`
- **THEN** the `每單位回饋` input and `消費取整` select SHALL appear, and switching back to `percent` SHALL hide them

#### Scenario: Non-per-unit save clears multiplier and spend rounding
- **GIVEN** the user entered `unit_reward = 3` and `spend_rounding = round` under `per_unit`
- **WHEN** the user switches `method` to `percent`, enters a rate, and saves
- **THEN** the request payload SHALL send `unit_reward: null` and `spend_rounding: 'keep'`

#### Scenario: Summary text displays reward multiplier and spend rounding
- **GIVEN** a `per_unit` rule with `unit_spend = 1`, `unit_reward = 3`, and `spend_rounding = round` on a `TWD` card
- **WHEN** `methodSummary` formats the rule
- **THEN** the output SHALL be `每 NT$1 給 3 單位（消費四捨五入）`

#### Scenario: Per-unit labels and summaries use the card's currency
- **GIVEN** a `USD` card with a `per_unit` rule (`unit_spend = 1`, `unit_reward = 3`, `spend_rounding = round`)
- **WHEN** the rule is shown in the reward rule sheet, account settings, overview, or entry form
- **THEN** the sheet method option SHALL read `每 US$X 一單位`, the spend row prefix SHALL be `US$`, and the rule summary SHALL read `每 US$1 給 3 單位（消費四捨五入）`
