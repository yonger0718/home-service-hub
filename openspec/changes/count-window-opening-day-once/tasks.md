## 1. Portfolio windows

- [x] 1.1 `_calculate_windowed_xirr` takes the opening row's day: the opening value is dated that day and the flows are those after it, up to today
- [x] 1.2 The portfolio windows in `get_portfolio_summary` pass the day of the row they open with; the per-holding windows keep their rule

## 2. Tests

- [x] 2.1 A buy and a sell on a first day that has a row: the series holds the row's value and no flow of that day
- [x] 2.2 A dividend on the row's day is left out, one of the next day is in
- [x] 2.3 A row one, two and three days before the first day, with a buy after the row
- [x] 2.4 A trade on the day of an older row; a window with no flow near its start; the per-holding window with a first-day buy
- [x] 2.5 The boundaries of the function: the row's day, the day after, today, the day after today, a row worth nothing

## 3. After the release

- [ ] 3.1 Archive this change once the API that carries it is live
