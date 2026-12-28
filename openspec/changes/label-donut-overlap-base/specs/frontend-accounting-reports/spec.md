## ADDED Requirements

### Requirement: Donut of overlapping tag rows

A saved report drawn as 圓環 SHALL have one base: the rows above zero added up. Arcs and legend shares SHALL divide by it; a zero or negative row SHALL take no share of the ring (it does not advance the angle; the ring's existing minimum stroke for a row is unchanged) and SHALL read a share of —. The centre SHALL show 合計 from `totals`. When the response is `overlapping` and the base is above zero, a line next to the ring SHALL read 「合計依標籤計」 with that base, and the ring SHALL name it as its description.

#### Scenario: One entry with two tags
- **GIVEN** a 圓環 report grouped by 標籤 whose rows are 家用 900 and 朋友 600 while `totals` say 900, because one 600 entry carries both tags
- **THEN** the two arcs SHALL be 60 % and 40 % of the ring and fill it, the legend SHALL read 家用 60.0% and 朋友 40.0%, the centre SHALL read 合計 $900, and the line next to the ring SHALL read 合計依標籤計 $1,500

#### Scenario: A negative row
- **GIVEN** overlapping rows 家用 800, 退款 −200 and 朋友 200 while `totals` say 600
- **THEN** the base SHALL be 1,000: the arcs SHALL be 80 % and 20 % and fill the ring, the legend SHALL read 家用 80.0%, 退款 — and 朋友 20.0%, and the line SHALL read 合計依標籤計 $1,000（不含 1 項零或負值）
- **AND** the centre SHALL read 合計 $600 and the table's 合計 row SHALL stay the rows netted, 800

#### Scenario: Rows that cancel out
- **GIVEN** overlapping rows 家用 100 and 退款 −100
- **THEN** the base SHALL be 100: 家用 SHALL fill the ring and read 100.0%, 退款 SHALL read —, and the line SHALL read 合計依標籤計 $100（不含 1 項零或負值）

#### Scenario: No row above zero
- **GIVEN** overlapping rows that are all zero or negative
- **THEN** the ring SHALL have no arcs, every legend share SHALL read —, no 合計依標籤計 line SHALL be shown, and no invalid figure SHALL be rendered

#### Scenario: Count report
- **GIVEN** an overlapping 圓環 report of 筆數 whose rows are 1,200 and 300
- **THEN** the line SHALL read 合計依標籤計 1,500, without a currency sign

#### Scenario: Rows that do not overlap
- **GIVEN** a 圓環 report whose response has `overlapping: false`
- **THEN** no 合計依標籤計 line SHALL be shown and the ring SHALL have no description; the arcs and legend shares SHALL follow the same base rule

#### Scenario: Overlapping rows drawn as another chart
- **GIVEN** an `overlapping` response drawn as 長條
- **THEN** no 合計依標籤計 line SHALL be shown
