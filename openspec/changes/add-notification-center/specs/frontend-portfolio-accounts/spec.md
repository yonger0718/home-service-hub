## MODIFIED Requirements

### Requirement: Master-detail layout on wide screens

At ≥ 1024px `/portfolio/accounts` and `/portfolio/accounts/:id` SHALL render as one page: a left column (at most 360px) with the 現金帳戶總額 · TWD card and one card per account, and a right column with the selected account's detail (header, balance chart, cash transactions). The selected card SHALL carry a `--app-primary` ring and `aria-pressed="true"`. `/portfolio/accounts` SHALL select the first active account. Below 1024px the existing two-page flow SHALL remain. Both URLs SHALL be one route (a URL matcher), so a selection change, including the first auto-selection (one `replaceUrl` navigation), SHALL not remount the page. The page SHALL NOT write the shell's pane state: its detail is always visible, so the sidebar keeps its stored width (polish-layout-v2 D4). An unknown `:id` SHALL select no card and show an empty detail: the placeholder header (讀取中 / 現金帳戶), the empty states and the two load-error toasts. The 現金帳戶總額 figure SHALL be the server `total_target_balance` minus the `target_balance` of every overdraft account (`native_balance < 0`), and the footnote SHALL count those accounts. The list SHALL keep the API default `include_inactive=false`, so 已停用 cards appear only when inactive accounts are requested. The list and the detail SHALL refresh each other after a cash-ledger change (a recorded cash flow, a created or deleted cash transaction, an account edit).

#### Scenario: Wide list selects the first account
- **WHEN** the owner opens `/portfolio/accounts` at 1440px
- **THEN** the first active account SHALL be selected and its detail shown on the right

#### Scenario: Account cards
- **WHEN** the left column renders
- **THEN** the total card SHALL use the accent background with a footnote naming accounts left out of the total
- **AND** each account card SHALL show icon, nickname, `broker · currency` and native balance, a negative balance in `--app-trend-negative`, and a 未記錄入金 tag when deposits are missing

#### Scenario: Narrow keeps two pages
- **WHEN** the owner taps an account at 390px
- **THEN** the router navigates to `/portfolio/accounts/:id` as today

#### Scenario: Sidebar keeps its width
- **GIVEN** the sidebar is expanded and auto-collapse is on
- **WHEN** the owner opens `/portfolio/accounts/1` at 1440 px
- **THEN** the sidebar SHALL stay expanded
