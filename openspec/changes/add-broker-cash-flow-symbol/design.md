## Decisions

1. **The symbol comes from the file's own column.** The Firstrade export fills 代號 on dividend lines. The description is never parsed for a name or a ticker: a row without a usable 代號 is stored without a symbol, as before.
2. **Stored as stated or not at all.** A symbol is upper-cased and trimmed. Anything that is not one plain symbol of at most 32 characters (letters, digits, `.`, `-`, a space inside) is not stored; it is never cut or corrected. The row itself is booked either way.
3. **Not in the fingerprint.** The fingerprint of every row is what it was. A test pins the fingerprints of one invented file to the values the release before this change computes, so a stored row stays a duplicate.
4. **A stored row is named by its fingerprint, or by all the fields the fingerprint is made of.** The ledger holds dividends that an import before the present fingerprint stored: their day, type, amount, currency and description are exactly the file row's, their stored fingerprint is another. Such a row is the file's row when no stored row carries the file row's fingerprint, exactly one stored row has those five fields, and no other line of the file owns that row by its stored fingerprint. The duplicate rules also recognise a row by day, type and amount alone, which names no single stored row; that duplicate, and one that two stored rows answer to, is counted (`not_identified`) and not filled. The stored fingerprint is left as it is.
5. **Fill only what is empty.** The update statement itself carries the condition "this id, the fingerprint it was stored under, symbol empty" and must change exactly one row; otherwise the import is refused with `preview_changed` and nothing of the file is written. A stored symbol that differs from the file's is counted (`differ`) and kept.
6. **The value names the fills.** The confirmation value is computed from the file, the hold day, every row's outcome and, when there are any, the list of (stored row id, fingerprint, symbol) to fill. A ledger row that gets or loses a symbol between the dry run and the import changes the value. With no fill the value is computed as before, so nothing changes for a file without dividends.
7. **Held rows are not filled.** A row of the two most recent market days is not looked at, as for every other outcome.
8. **Tax rows of dividends carry the dividend's symbol.** They are made from the same file line. Tax rows the ledger already has are filled the same way, by their own fingerprint.

## Risks

- A wrong 代號 in the broker's file would be stored. It is visible in the row and the next change shows rows it cannot match; a stored symbol is not overwritten by a later file, so a correction is a manual edit.
- The downgrade loses the symbols. They can be filled again from the files; production is not downgraded.
