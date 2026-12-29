## ADDED Requirements

### Requirement: Remark beside the lifetime XIRR
While `5Y` (the lifetime figure) is selected, the summary's `portfolio_xirr_note` is not blank and the card shows a figure, the XIRR card SHALL show a `註記` button in its footnote line that opens the note as text inside the card: an expandable note, not a tooltip. Otherwise neither the button nor the note SHALL be rendered. The note SHALL close when the range or its text changes, and SHALL never be shown together with `資料不完整`.

#### Scenario: A note is set and 5Y is selected
- **WHEN** the summary carries a `portfolio_xirr_note` and the user selects `5Y`
- **THEN** the XIRR card SHALL show the lifetime figure and a closed `註記` button
- **AND** the button SHALL carry `aria-expanded` and have a hit area of at least 44 px
- **AND** a click on the button SHALL show the note's text inside the card, below the footnote, with `aria-controls` naming it
- **AND** a second click SHALL hide it

#### Scenario: Another range is selected
- **WHEN** the summary carries a note and the user selects `1M`, `3M`, `YTD` or `1Y`
- **THEN** the card SHALL show no `註記` button and no note

#### Scenario: No note
- **WHEN** the summary carries no `portfolio_xirr_note`, or a blank one
- **THEN** the card SHALL show no `註記` button on any range

#### Scenario: No lifetime figure
- **WHEN** the summary carries a note and no `portfolio_xirr`
- **THEN** on `5Y` the card SHALL show no `註記` button

#### Scenario: The range or the text changes while the note is open
- **WHEN** the note is open and the user selects another range and comes back, or a reload brings another text
- **THEN** the note SHALL be closed

#### Scenario: A reload brings the same text
- **WHEN** the note is open and the summary is reloaded with the same `portfolio_xirr_note`
- **THEN** the note SHALL stay open

#### Scenario: A window is listed as incomplete and a note is set
- **WHEN** the summary lists the `3m` window in `portfolio_xirr_incomplete` and carries a note
- **THEN** on `3M` the card SHALL show `資料不完整` and no `註記`
- **AND** on `5Y` the card SHALL show `註記` and no `資料不完整`

#### Scenario: Markup in the note
- **WHEN** the note contains HTML tags
- **THEN** the opened note SHALL show the tags as characters and SHALL contain no element made from them
