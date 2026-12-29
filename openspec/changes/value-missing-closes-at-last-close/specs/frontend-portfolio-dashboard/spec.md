## ADDED Requirements

### Requirement: Period figures are withheld for incomplete data

The dashboard SHALL NOT show a period figure that the API marks as built on an incomplete snapshot row. It SHALL show 「—」 in its place together with visible text saying the data is incomplete; the reason SHALL also be available as a tooltip reachable by keyboard.

#### Scenario: Window XIRR listed as incomplete
- **WHEN** the summary's `portfolio_xirr_incomplete` names the window of the selected range
- **THEN** the 年化報酬率 XIRR card shows 「—」 and its footnote ends with ` · 資料不完整`
- **AND** the tooltip of 「—」 names the opening day and the symbols that had no price
- **AND** a figure the API still sent for that window is not shown

#### Scenario: Other ranges keep their figure
- **WHEN** the selected range is not listed, or is 5Y (the lifetime figure)
- **THEN** the card shows the figure and no note

#### Scenario: 區間損益 with an incomplete end
- **WHEN** the first or the last raw history point of the selected range has `valuation_incomplete: true`
- **THEN** the badge reads 區間損益（資料不完整） with 「—」 and no amount

#### Scenario: An incomplete point between the ends does not hold the amount back
- **WHEN** only a point between the first and the last is flagged
- **THEN** the badge shows the amount as before

#### Scenario: An API without the fields
- **WHEN** the summary has no `portfolio_xirr_incomplete` and the history points have no `valuation_incomplete`
- **THEN** both displays behave as before this requirement
