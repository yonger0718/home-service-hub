## 1. Two decimals for foreign-currency money text

- [x] `format.ts`: fixed two decimals outside TWD and JPY in `formatMoney`, `formatSigned`, `formatSignedShort` and `formatAmount`; zero test on the rounded text; `formatNumber` left unpadded; `formatMagnitude` added
- [x] 併入拆帳 set label uses `formatMagnitude` (whole units for JPY and TWD originals, two decimals otherwise)
- [x] Debit balance warning keeps its exact-decimal text; tests pin a 16-digit shortfall and hold the text equal to `formatMoney` for ordinary values
- [x] `formatAmount` writes an unsigned zero for a value that rounds to zero
- [x] Portfolio cash-row delete confirmation pads a foreign amount to two decimals
- [x] Unit tests: direct formatter cases (padding, grouping, rounding, zero, sign, TWD, JPY, unknown code) and the expectations that spelled a foreign amount without trailing zeros
- [x] `add-debit-balance-warning` spec and proposal name TWD and JPY as whole-unit currencies
- [x] Before / after screenshots of the accounts page, the account page and the bill rows with invented data (kept outside the repository)

## 2. Archive

- [ ] Archive `null-available-credit-for-split-families` first: this change's copy of 「Accounts list page」 refers to the 「Unknown available credit」 requirement that only that change adds
