## Why

After a broker file import a caller can only read the per-broker balance (`GET /api/portfolio/broker-cash-flows`). The rows themselves cannot be listed: the accounts route `GET /accounts/{account_id}/cash-transactions` reads the legacy ledger, which holds the Cathay TWD cash only, and answers nothing for the foreign brokers. So an agent that imports a Firstrade file cannot check, row by row, what the import wrote (dates, types, amounts, the withheld-tax rows).

## What Changes

- New read route `GET /api/portfolio/broker-cash-flows/rows`: the stored `broker_cash_flows` rows as a page `{items, total, offset, limit}`.
- Filters: `broker`, `date_from`, `date_to` (both inclusive), `type`. Paging: `offset` (default 0), `limit` (default 50, at most 200). Order is fixed: date descending, then id descending.
- An item carries `id`, `broker`, `date`, `type`, `amount` (a string, signed, four decimals), `currency`, `note`, `created_at`, and `symbol` once the column exists (`add-broker-cash-flow-symbol`; null for a row without one). The import fingerprint and the rate column are not returned.
- Reads only: one count query and one page query. A token with the `read` scope may call it (`read` covers every `GET`).
- `TW_CATHAY` is a valid broker value and answers an empty page: its cash is in the legacy ledger.

Owner ruling 2026-12-28: add the route with this shape.

## Impact

- Spec: `stock-portfolio-broker-cash-flows` (one added requirement).
- Code: `services/stock-portfolio-service/app/routers/cash_flows.py`, `app/services/cash_flow_service.py` (`list_rows`), `app/schemas/portfolio.py`, tests, the README route table. No migration, no change to an existing route.
