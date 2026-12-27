## Why

The ledger's money formatter printed a foreign amount with "up to two decimals", so trailing zeros were dropped: `US$120.5`, `US$100`, `US$0.3`. The debit balance warning (PR #577) already writes two decimals (`US$120.50`), so the same balance read differently on the notification page and on the accounts page. Owner ruling 2026-12-27: every foreign-currency amount shows two decimals, TWD stays whole.

## What Changes

- `components/accounting/format.ts`: `formatMoney`, `formatSigned`, `formatSignedShort` (below 1,000) and `formatAmount` write exactly two decimals for every currency other than TWD and JPY (`US$120.50`, `US$100.00`, `US$0.30`, `US$0.00`); TWD and JPY stay whole. Sign rule, currency marks, grouping and rounding (half away from zero) are unchanged; "zero carries no sign" now tests the rounded text instead of the literal `0`.
- `formatNumber` (bare number without a mark: amount fields after a calculation, the fee sheet, the installment amount, reward points, a statement line of unknown currency) keeps "up to two decimals, no padding": it feeds editable fields and figures that are no money.
- New `formatMagnitude` (the number part of a money text) for the 併入拆帳 set label, which writes the currency once: `12.50 + 6.00 = USD 18.50`; JPY originals stay `3,000 + 3,000 = JPY 6,000`.
- The debit balance warning keeps writing its amounts from exact decimals (a float cannot hold every cent of a 16-digit amount); its texts are unchanged, and a test holds them equal to `formatMoney` for ordinary values so the two cannot drift apart.
- `formatAmount` no longer writes a negative zero (`USD -0.00`) for a value that rounds to zero.
- The portfolio cash-row delete confirmation writes `+120.50 USD` instead of `+120.5 USD`. The portfolio's other amounts already had fixed decimals (`formatNativeAmount`, the `nativeAmount` pipe, `formatCash`, `ui/format.ts`).
- Spec wording of `add-debit-balance-warning` names TWD and JPY as the whole-unit currencies (it named TWD only; the code already treated JPY the same).

Not changed: amounts sent to the API, stored values, prices, quantities, rates, percentages, compact forms (`k`, `M`, 萬, 億), report tables and charts (whole units of the main currency), the e-invoice amount (already two decimals when fractional).

## Impact

- **Frontend**: `frontend/src/app/components/accounting/format.ts`, `accounting/inbox/inbox-view.ts`, `notifications/sources/debit.ts`, `portfolio/accounts/account-detail.ts`, and the unit tests that spelled a foreign amount without its trailing zeros.
- **Specs**: `frontend-accounting-ledger` (new requirement; 「Accounts list page」 and 「Entry detail view」 reworded). 「Accounts list page」 is also modified by the unarchived change `null-available-credit-for-split-families`; both changes now carry the same balance wording and this change's block includes that change's text, so the two can be archived in either order.
- **API / Data / Migration**: none.
