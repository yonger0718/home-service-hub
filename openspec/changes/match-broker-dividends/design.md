## Context

`dividends` has one row per foreign symbol and ex-date, across every broker, written nightly from the quote source and rewritten while its source is that job. `broker_cash_flows` has what each broker paid, per broker, with a symbol and without any reference to the estimate. The estimate's amount is the per-share dividend times the shares held before the ex-date; the broker's is the same before tax, give or take a cent of rounding.

## Decisions

### Computed on read, from plain values

`match(estimates, trades, cash_rows, as_of)` takes value objects and returns value objects. The loader reads columns, not ORM objects, so a symbol written by a bulk update in the same transaction is seen. Every reader calls `lines(db, as_of=today)`; nothing caches a pairing, so there is no state to migrate, repair or get out of step with the nightly rewrite of the estimates.

`as_of` only separates `estimated` from `overdue`. It changes no amount, so a replayed day does not depend on the day it is replayed.

### The pairing key is broker and symbol, the ex-date is found by the row's day

A broker row belongs to the latest ex-date on or before its day, at most 60 days back. Looking for "the nearest amount" would let one row slide between two monthly payments of the same size; looking by day does not. The amount then only confirms: 2 % or two cents, gross against gross, because the broker's tax is a separate row and the estimate knows no tax.

### Nothing is chosen between candidates

Two rows inside the tolerance under one ex-date, or one row outside it, give `ambiguous`. The broker rows count (that money arrived) and the share does not (it would be the same money a second time). First-come pairing would make the result depend on which row has the lower id.

### Shares per broker

An estimate is cut by the quantity each broker held before the ex-date, from the stored trades. Splits are not applied (the trade table has none for foreign symbols); a split between two brokers' purchases makes the cut approximate, and the tolerance then reports a mismatch instead of hiding it.

### A row without a symbol counts nowhere

It cannot be set against an estimate, so counting it would count the estimate's money twice. It is listed with `no_symbol`. The same holds for a tax row that no single dividend row answers for.

### Stored snapshot rows: a shift in the import, a replacement by hand

The import reads the counted dividends before and after its own writes and adds the difference to each stored row. That is exact, changes nothing the import did not cause, and cannot be applied twice. The script replaces the stored figure by the one a replay writes: it can be run again safely and is for rows changed outside an import.

## Risks

- A broker file that is imported late leaves `overdue` estimates counted before tax until it arrives. That is what the state is for.
- The summary now reads the foreign trades and the dividend and fee cash rows on every call: three small queries.
