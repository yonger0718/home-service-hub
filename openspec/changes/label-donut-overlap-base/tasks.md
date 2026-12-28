## 1. Saved report donut

- [x] 1.1 Line 「合計依標籤計 N」 next to the ring when the breakdown is `overlapping`; the ring's `aria-describedby` points at it
- [x] 1.2 Centre stays 合計 from `totals`; legend shares and arcs use the rows added up
- [x] 1.3 No line and no markup change when the rows do not overlap
- [x] 1.4 One base (rows above zero added up) for arcs, legend shares and the line; rows left off the ring are counted in the line; no line when nothing is drawn

## 2. Tests

- [x] 2.1 Arc maths: overlapping rows, rows that add up to the period, one row, zero sum, zero and negative rows
- [x] 2.2 Component: line, centre, legend, description id; no line without overlap; zero sum; negative row
- [x] 2.3 Mixed positive and negative rows, cancelling rows, count report, overlapping rows as bars, no rows, non-overlapping donut with a negative row

## 3. After the release

- [ ] 3.1 Archive this change once the SPA that carries it is live
