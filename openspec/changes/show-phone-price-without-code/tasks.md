## 1. Holdings row

- [x] 1.1 A formatter for a narrow row: symbol and number, pence as `p`, the code kept when there is no symbol
- [x] 1.2 Below 760 px the collapsed row's foreign price uses it; wide screens and the detail panel keep the code
- [x] 1.3 The short price is hidden from assistive technology; the full price stays in visually hidden text, so the row's accessible name does not change
- [x] 1.4 A short form of the money formatter (sign, symbol, grouped number); below 760 px the row's PnL amount uses it, with the full amount in visually hidden text

## 2. Tests

- [x] 2.1 The formatter: symbols, pence, no symbol, home currency, missing value, rounded zero
- [x] 2.2 The row on a phone and on a wide screen for a foreign, a pence and a home-currency holding; the detail panel
- [x] 2.3 The row's accessible name on a phone for a foreign, a pence and a home-currency holding; no hidden copy on a wide screen
- [x] 2.4 The PnL on a phone for a foreign, a pence, a no-symbol and a home-currency holding; the wide-screen row and the detail panel; the accessible name

## 3. After the release

- [ ] 3.1 Archive this change once the SPA that carries it is live
