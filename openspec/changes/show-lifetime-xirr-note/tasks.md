## 1. Service

- [x] 1.1 `lifetime_xirr_note()` reads `PORTFOLIO_LIFETIME_XIRR_NOTE`: one line, trimmed, `None` when blank, cut at 200 characters with an ellipsis
- [x] 1.2 `PortfolioSummary.portfolio_xirr_note`
- [x] 1.3 `.env.example` and the service README

## 2. Dashboard

- [x] 2.1 `lifetimeXirrNote(summary, range)`: 5Y only, a figure present, a note that is not blank
- [x] 2.2 註記 button and the note inside the XIRR card; closed when the range or the text changes
- [x] 2.3 Never together with 資料不完整 (5Y is never listed as incomplete)

## 3. Verification

- [x] 3.1 Service tests: unset, empty, blank, set, line breaks, exactly 200, over 200, the summary and the route
- [x] 3.2 Dashboard tests: no note, closed and open, the window ranges, a reload, markup printed as text, no figure, a listed window
- [ ] 3.3 Screenshots at 390 and 1440 with an invented sentence
- [ ] 3.4 Deploy (owner's go); the owner sets the value
