## ADDED Requirements

### Requirement: Donut of overlapping tag rows

In a saved report drawn as 圓環, each arc and legend share SHALL be the row over the rows added up, so the arcs make exactly one circle; the centre SHALL show 合計 from `totals`. When the response is `overlapping`, a line next to the ring SHALL read 「合計依標籤計」 with the rows added up, and the ring SHALL name it as its description.

#### Scenario: One entry with two tags
- **GIVEN** a 圓環 report grouped by 標籤 whose rows are 家用 900 and 朋友 600 while `totals` say 900, because one 600 entry carries both tags
- **THEN** the two arcs SHALL be 60 % and 40 % of the ring and fill it, the legend SHALL read 家用 60.0% and 朋友 40.0%, the centre SHALL read 合計 $900, and the line next to the ring SHALL read 合計依標籤計 $1,500

#### Scenario: Rows that do not overlap
- **GIVEN** a 圓環 report whose response has `overlapping: false`
- **THEN** no 合計依標籤計 line SHALL be shown, the ring SHALL have no description, and the note under the table's 合計 row SHALL be absent as before

#### Scenario: Zero and negative rows
- **GIVEN** a 圓環 report with overlapping rows
- **WHEN** a row is zero or negative
- **THEN** it SHALL take no room on the ring and the other arcs SHALL still fill the circle
- **WHEN** the rows add up to zero
- **THEN** the ring SHALL have no arcs, the legend shares SHALL read —, the line SHALL read 合計依標籤計 $0, and no invalid figure SHALL be rendered
