## 1. Two decimals for foreign-currency money text

- [x] `format.ts`: fixed two decimals outside TWD and JPY in `formatMoney`, `formatSigned`, `formatSignedShort` and `formatAmount`; zero test on the rounded text; `formatNumber` left unpadded; `formatMagnitude` added
- [x] 併入拆帳 set label uses `formatMagnitude` (whole units for JPY and TWD originals, two decimals otherwise)
- [x] Debit balance warning writes through `formatMoney`; its tests pass unchanged
- [x] Portfolio cash-row delete confirmation pads a foreign amount to two decimals
- [x] Unit tests: direct formatter cases (padding, grouping, rounding, zero, sign, TWD, JPY, unknown code) and the expectations that spelled a foreign amount without trailing zeros
- [x] `add-debit-balance-warning` spec and proposal name TWD and JPY as whole-unit currencies
- [x] Before / after screenshots of the accounts page, the account page and the bill rows with invented data (kept outside the repository)
