## MODIFIED Requirements

### Requirement: Phone summary density

Below 760 px each collapsed holdings row SHALL use two lines: name and market value, then `quantity 股 · price · day change` and the PnL with its percentage. There the day change SHALL be the day-change percent alone, in the trend colour of the value it prints; the per-share amount SHALL NOT be shown. (The 2 × 2 KPI grid is part of the modified Bento KPI grid requirement.)

#### Scenario: Phone dashboard
- **WHEN** `/portfolio` renders at 390 px
- **THEN** each collapsed holdings row SHALL be at most two text lines tall

#### Scenario: Day change on a phone
- **GIVEN** a holding whose day change is −5.00 per share and −0.77 %
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show `−0.8%` in the negative trend colour and SHALL NOT show `−5.00`

#### Scenario: Day change on a wide screen
- **GIVEN** the same holding
- **WHEN** `/portfolio` renders at 1440 px
- **THEN** its row SHALL show `−5.00 (−0.8%)`

#### Scenario: A percent that prints zero or is missing
- **GIVEN** a holding whose day change is +0.03 per share and 0.02 %, and one with no day-change percent
- **WHEN** `/portfolio` renders at 390 px
- **THEN** the first SHALL show `0.0%` and the second `—`, neither in a trend colour
