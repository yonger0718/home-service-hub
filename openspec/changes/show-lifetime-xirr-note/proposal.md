## Why

The lifetime XIRR can be right by the ledger and still need a word beside it: an opening position booked at its cost on the day the ledger starts, for instance, was held longer than the ledger says, so the lifetime figure is somewhat too high. Rebuilding such a position from older broker records is a separate decision. Until then the figure should say so where it is shown.

What the remark says is the owner's own and about the owner's own account. This repository is public, so the sentence cannot live in the code.

## What Changes

- A new optional setting of the portfolio service, `PORTFOLIO_LIFETIME_XIRR_NOTE`: free text written on the host.
- `GET /api/portfolio/summary` answers it as `portfolio_xirr_note`: the text on one line (runs of white space, line breaks included, become one space; ends trimmed), `null` when the setting is unset, empty or blank. At most 200 characters; a longer value is cut to 200 and ends with an ellipsis.
- The dashboard's XIRR card shows a 註記 button while 5Y (the lifetime figure) is selected, the note is not empty and there is a figure. The button opens the text inside the card, the same expandable note the card uses for 資料不完整; it is not a tooltip. Without a note nothing is rendered and the card is as before.
- The text is printed as text. The service changes no figure because of it.

Not in this change: any change to how an opening position enters XIRR.

## Impact

- Specs: `stock-portfolio-xirr`, `frontend-portfolio-dashboard` (one requirement added to each).
- Code: `services/stock-portfolio-service/app/services/portfolio_service.py`, `app/schemas/portfolio.py`, `.env.example`, the service README; `frontend/src/app/components/portfolio/dashboard/` and `frontend/src/app/models/portfolio.model.ts`; tests. No migration, no stored data.
- Deploy: API before the SPA. An older API sends no field and the SPA shows no button. The value is set by the owner in the service's environment.
