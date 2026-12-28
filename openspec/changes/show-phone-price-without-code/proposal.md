## Why

Below 760 px a collapsed holdings row reads `quantity 股 · price · day change`. A foreign holding's price carries the ISO code after the number (`412.35 USD`), which is the widest part of the line: after the day change became the percent alone (#162, `show-phone-day-change-percent`) one foreign row was still cut short at 390 px.

## What Changes

- Below 760 px the price of a foreign holding in the collapsed row shows the currency's symbol and the number, without the ISO code: `US$412.35`, pence as `8050.0000p`. The symbols are the ledger's.
- A currency that has no symbol keeps its code (`12.00 CHF`), so the row still says what the number is in.
- The row is a button that takes its accessible name from its content, so the short price is hidden from assistive technology and the full price (`412.35 USD`, `8050.0000 GBp`) stays in visually hidden text: the row's name is the same as from 760 px up.
- The PnL amount on the right of the same row is written the same way below 760 px: `−US$3,318.00 (−6.3%)` for `−3,318.00 USD (−6.3%)`, pence as `+6,000.00p`. The sign stays in front; grouping, decimals, colour and the percent are unchanged; the accessible name keeps the full amount.
- A home-currency price and PnL are unchanged. From 760 px up the row is unchanged (`412.35 USD`, `−3,318.00 USD`). The detail panel is unchanged on every width.

Owner rulings 2026-12-28: on phones drop the currency code and keep the currency symbol; write the PnL with the symbol as well.

Not in this change: rows that are still cut at 360 px for other reasons (a long quantity and price in the home currency, or a long foreign price).

## Impact

- Spec: `frontend-portfolio-dashboard` (two requirements added).
- Code: `frontend/src/app/pipes/native-amount.pipe.ts` (short forms of the two formatters; the existing formatters and the pipe are unchanged), `frontend/src/app/components/portfolio/dashboard/dashboard.{ts,html}`, tests. No API change.
