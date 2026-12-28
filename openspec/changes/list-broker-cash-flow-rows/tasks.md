## 1. Route

- [x] 1.1 `cash_flow_service.list_rows`: filters, inclusive dates, fixed order, one count and one page query
- [x] 1.2 `GET /broker-cash-flows/rows` with the page wrapper; 422 for values out of range and for `date_from` after `date_to`
- [x] 1.3 Item schema without the fingerprint and the rate; amount as a signed string with four decimals

## 2. Tests

- [x] 2.1 Filters alone and combined, inclusive dates, order, paging, limits, 422s
- [x] 2.2 The fingerprint and the rate are absent; nothing of a row is logged
- [x] 2.3 A read is two SELECT statements and leaves the table as it was; the path takes no writing method
- [x] 2.4 Token scopes: a `read` label lists, a `write`-only label gets 403, no token gets 401
- [x] 2.5 The balances route `GET /broker-cash-flows` is unchanged

## 3. After the release

- [ ] 3.1 Add the route to the agent's import reference (text shown to the owner first)
- [ ] 3.2 Archive this change once the release that carries it is live
