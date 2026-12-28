## Why

The four semantic colours (danger, success, warning, dividend) were four near-identical muted blue-violets: danger and dividend differed by 5 (CIEDE2000), most of them failed 4.5:1 as small text in the light theme, and the marks that had to stand out (overdue, the notification count, delete, error banners, over budget, switched on, settled) therefore used the market red and green directly. On the investment pages red meant both "up" and "overdue", green both "down" and "done". Owner ruling 2026-12-27: option A of the proposal (berry / cyan-blue / amber / violet), dividend keeps its own hue, the accounting amount red / green and the reports 多花 red are not touched, the count pill follows danger, and the dark amber must stay at least 10 away from the market colours under simulated red-green colour blindness.

## What Changes

- `styles.scss`: one ink and one soft fill per role in both themes. Light: danger `#a21774`, success `#0d6b82`, warning `#694902`, dividend `#824aa7`; dark: `#fd73c5`, `#58c7e7`, `#fdcc5b`, `#cc92f5`. The soft fill is the ink at 12 % (light) / 16 % (dark). New `--app-on-state` (text on a solid fill of an ink) and `--app-slate` (the former blue-grey, for marks that are not a state).
- One warning colour: `--app-banner-warn` / `--app-banner-warn-soft` are removed; their users take `--app-warning` / `--app-state-warning-bg`.
- The dark amber is `#fdcc5b`, brighter and more saturated than the proposal's `#f1c881`, so that its simulated distance from the market green is 12.2 instead of 6.0 (deuteranopia 16.0 / 19.1, protanopia 27.3 / 12.2 against red / green).
- The 42 places that named the market red / green for a state take the semantic tokens: notification count pill and dots, overdue text and icon, error banner and form errors, delete buttons, over-budget bar and note, import failure dot (danger); switches, 已結清, 發票已對上, 回饋 pill, saved flash, import success dot (success). Text that is an amount keeps the market pair even next to state marks: the amount on the category picker's chosen row, the entry form's 手續費 chip (the suggested fee and the added fee) and the income amount of a portfolio timeline row.
- Seven status pills (已逾期 ×3, 已過期 ×2, 需檢查 ×2) used the accounting amount tone on the warning fill; that ink is under 4.5:1 on the amber fill and flips with the 支出收入顏色 setting. Overdue / expired take danger on its own fill, 需檢查 takes warning on its own fill.
- Toast success / failure icons take the other theme's success / danger ink (the toast surface is the inverse of the page).
- Chart fills that are not a state stop using semantic inks: the asset bar's 交割戶現金 and 期貨權益 segments and the 持股配置 series use `--app-series-5`, `--app-series-6` and `--app-slate` (the same hex values as before, so these do not change on screen). The calendar's 發票 mark and dot take `--app-slate`, so they still differ from the amber bill dot.

Not changed: market colours and the gain / loss setting, accounting amount colours and the 支出收入顏色 setting, the reports 多花 / 少花 colours, chart series colours, category and account colours, the primary colour.

## Impact

- **Frontend**: `frontend/src/styles.scss`, 34 component stylesheets, `portfolio/dashboard/dashboard-math.ts`, and the tests that name the tokens (`theme/contrast.spec.ts` gains the semantic-colour checks: pinned values, contrast, colour difference with and without simulated colour blindness, and a guard that components do not name the market colours for a state).
- **Specs**: `frontend-design-system` (token requirement reworded, five requirements added), `frontend-inventory` (the badge requirement is replaced: its name and scenario said slate), `frontend-app-shell`, `frontend-notification-center`, `frontend-accounting-reports`, `frontend-accounting-ledger` (token names).
- **API / Data / Migration**: none.
