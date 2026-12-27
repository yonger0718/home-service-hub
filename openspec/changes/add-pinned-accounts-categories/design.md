## Context

Written against `main` at `de2f0d76`. `app-account-picker` serves the entry form (帳戶, and 系統 adjustments), both sides of a transfer and the repayment account of a schedule. `app-category-picker` serves the entry form and the inbox record sheet. Both read lists the API already returns in full, so a flag on each row reaches every picker with no extra request.

## Decisions

**D1. Storage: one boolean column on `account` and on `category`.** Owner ruling 1. The lists already carry every column, a deleted row takes its pin with it, and nothing has to be cleaned up. The alternative, a list of ids in the reconciliation settings document, needs no migration but is unreadable where reconciliation is off and would keep ids of deleted rows.

**D2. Own toggle routes, `write` scope.** `PUT /accounts/{id}` sets `settings_locally_edited`, which stops the MOZE backup import from refreshing that account's settings; a pin is a display mark and must not have that effect. So the flag has its own route and the account write does not accept it. The category route sits on the settings `write` router (`admin` passes too): every other category write stays `admin`. A pin is undone by the same call, which is what the owner's 2026-11-19 rule asks of a `write` action. The body is `{"pinned": bool}` and nothing else, the wanted state rather than a flip, so a repeated request is harmless. "Writes the flag and nothing else" includes the row's `updated_at`: `account` carries `TimestampMixin` (`onupdate=now()`), so the toggle is one UPDATE that names `updated_at` and gives it its own value back instead of an ORM assignment (`category` has no timestamp column). Nothing reads `account.updated_at` today (no route returns it, no import, sync or ordering uses it); it is kept true so that it can be trusted later as "last edited".

**D3. Imports never touch the flag.** Owner addition 4. Neither MOZE import names `is_pinned`: a first import creates rows unpinned (the column default) and a re-import leaves every row's flag as it is, pinned or not, whatever `settings_locally_edited` says. Tests cover both values of that flag.

**D4. Pin and unpin on the settings pages.** Owner ruling 2. 帳戶設定 gets a 釘選 switch in 其他, above 封存帳戶; it saves at once through the pin route and is not part of the page's dirty form (the same pattern as the logo upload on that page: an immediate write that leaves the form, its baseline and the 未儲存 count alone). 設定 › 類別 gets a pin button on every row, main and sub, next to 隱藏. Both controls are absent when the API does not report the field. The two pin writes belong to the root data service, not to the page: they are sent when asked for and are not cancelled when the page is destroyed, because the account switch sits beside a form with its own 儲存, and that save can answer first and close the page. The account-list refresh happens in the service; the failure message of the account switch has a subscription of its own that is not tied to the page. On 設定 › 類別 the row takes its state from the write's answer before the list is re-read, so a failed re-read cannot leave a stale button behind.

**D5. Account picker order.** A 釘選 section first, then the sections as before. It holds the pinned accounts that are offered and not archived, in the order of the account list (group order, then the account's sort value, then name). A pinned account leaves its group, so it is listed once and keyboard navigation, which is keyed by account id, follows the screen. A group left empty is not shown. A pinned archived account is not in 釘選; where archived accounts are offered it stays in 已封存. An excluded account (the other side of a transfer) is not offered, pinned or not. Search narrows 釘選 like any section. One set of pins serves every form (owner ruling 4).

**D6. 最近使用 skips pinned accounts.** Owner ruling 5. Otherwise the same account would show as a chip and as the first row.

**D7. Category picker order.** Owner ruling 3 and additions 1 and 2. Main page: the pinned main categories, then the pinned sub-categories, then every other main category. The design the owner approved did not say which of the first two groups leads; main categories do, because they are whole tiles the owner already knows by place, and the sub-category shortcuts read as an addition after them. Inside each group the order is the list's: pinned sub-categories follow their main category's place, then their own place under it. A pinned sub-category is labelled 「主分類 › 子分類」 so two with the same name stay apart, and one tap selects it with the same result as the two-tap path. It also stays under its main category, first on that page. Each record type has its own tree and the picker is given one tree, so a pin shows only under its own type.

**D8. Hidden and archived rows keep the flag.** Owner addition 3. A hidden category, a sub-category of a hidden main category and an archived account are not shown as pinned; nothing clears the flag, so showing or un-archiving the row brings the pin back.

**D9. No cap** (owner ruling 6).

**D10. A small pin mark.** Pinned tiles and the 釘選 section header carry a thumbtack icon so the changed order explains itself. The icon is decoration (`aria-hidden`); pinned tiles carry the word 釘選 for assistive technology.

## Risks

- A SPA deployed before the API would show no pins (the field is absent) and no pin controls; nothing breaks. The planned order is API first.
- The entry form keeps the category lists it has read while it stays open, so a pin made in settings shows the next time the form opens.
