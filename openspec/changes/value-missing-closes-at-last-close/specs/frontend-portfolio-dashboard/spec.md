## ADDED Requirements

### Requirement: Period figures are withheld for incomplete data

The dashboard SHALL NOT show a period figure that the API marks as built on an incomplete snapshot row. It SHALL show 「—」 in its place with visible text saying the data is incomplete. That text SHALL be a button that opens and closes the reason inside the same card; these notes SHALL NOT use a tooltip.

#### Scenario: The note is a button, not a tooltip
- **WHEN** either note is shown
- **THEN** it is a `button` of `type="button"` with `aria-expanded`, and `aria-controls` while open, so a click, a tap, Enter and Space all open and close the reason
- **AND** the reason is rendered inside the card, overlaying neither the card's title, its footnote nor the range buttons

#### Scenario: Window XIRR listed as incomplete
- **WHEN** the summary's `portfolio_xirr_incomplete` names the window of the selected range
- **THEN** the 年化報酬率 XIRR card shows 「—」 and its footnote ends with ` · 資料不完整`, where 資料不完整 is the button, collapsed
- **AND** a figure the API still sent for that window is not shown

#### Scenario: Opening the reason of the window XIRR
- **WHEN** the user activates the 資料不完整 button
- **THEN** the reason is shown inside the card, under the footnote: the opening day and up to five of the symbols that had no price, then 「等 N 檔」 when there are more
- **AND** `aria-expanded` is `true`, and activating the button again hides the reason

#### Scenario: Other ranges keep their figure
- **WHEN** the selected range is not listed, or is 5Y (the lifetime figure)
- **THEN** the card shows the figure and no button

#### Scenario: 區間損益 with an incomplete end
- **WHEN** the first or the last raw history point with stock data of the selected range has `valuation_incomplete: true`
- **THEN** the badge reads 區間損益（資料不完整）, a button, with 「—」 and no amount
- **AND** the reason it opens is shown under the header row of the 淨值走勢 card and says the day at the start or the end of the range had a holding with no close or FX rate

#### Scenario: A flagged point is never skipped
- **WHEN** a flagged point has no stock figures of its own (all five stock columns 0), or the points carry no net flow fields
- **THEN** the flagged point still counts as an end with stock data and the badge still reads 區間損益（資料不完整）, where an unflagged range in the same state would skip the point or show no badge

#### Scenario: 區間損益 of a range whose window is listed
- **WHEN** the summary's `portfolio_xirr_incomplete` names the window of the selected range (1M, 3M, YTD or 1Y) and no history point is flagged
- **THEN** the badge reads 區間損益（資料不完整） with 「—」 all the same: the chart of 3M, YTD and 1Y holds one row a week, so its first point can be days after the opening day the window is listed for
- **AND** the reason names that opening day and its symbols, also when a flagged end applies as well

#### Scenario: 5Y follows its own points only
- **WHEN** the selected range is 5Y
- **THEN** only its first and last points decide, whatever windows the summary lists

#### Scenario: An incomplete point between the ends does not hold the amount back
- **WHEN** only a point between the first and the last is flagged and the window is not listed
- **THEN** the badge shows the amount as before

#### Scenario: The reason closes with its range
- **WHEN** a reason is open and the range changes, or the note is no longer shown
- **THEN** the reason is closed, and it is closed when the note is shown again

#### Scenario: An API without the fields
- **WHEN** the summary has no `portfolio_xirr_incomplete` and the history points have no `valuation_incomplete`
- **THEN** both displays behave as before this requirement, with no button
