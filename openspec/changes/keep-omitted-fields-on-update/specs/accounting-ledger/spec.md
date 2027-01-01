## ADDED Requirements

### Requirement: Updates keep omitted optional fields

`PUT /api/accounting/entries/{id}`, `PUT /api/accounting/transfers/{group_id}`, existing full members (with `id`) of `PUT /api/accounting/splits/{group_id}` and `PUT /api/accounting/entries/{id}/split` SHALL keep the stored value of omitted keepable fields; sent values replace and `null` (`[]` for lists) clears. Required fields, `in_amount`, split groups, new members, `POST` routes and children stay unchanged.

#### Scenario: Omitted fields keep on entry update
- **GIVEN** an entry with name, merchant, description, category, project, time, posting date, invoice fields, tags and rule links
- **WHEN** `PUT /api/accounting/entries/{id}` sends only `account_id`, `kind` and `entry_date`
- **THEN** every omitted keepable field and the stored amount SHALL remain unchanged

#### Scenario: Explicit null clears
- **GIVEN** the same entry
- **WHEN** `PUT /api/accounting/entries/{id}` sends `null` for each nullable field and `[]` for `tags` and `reward_rule_ids`
- **THEN** every nullable field SHALL be cleared (`posted_date` reset to `entry_date`) and both lists SHALL be empty

#### Scenario: Transfer and split member keepable scopes
- **GIVEN** a transfer and a split with existing members
- **WHEN** `PUT /api/accounting/transfers/{group_id}` omits `entry_time`, `posted_date`, `category_id`, `name`, `merchant`, `description`, `project_id`, `tags` and `reward_rule_ids`
- **THEN** each leg SHALL keep its own stored values (including its own stored `category_id` without re-pairing; only an explicit `category_id` pairs both legs) while `out_amount` stays required and `in_amount` is not keepable
- **AND** on `PUT /api/accounting/splits/{group_id}` existing full members SHALL keep omitted member fields while `entry_date`, `entry_time`, `posted_date` and `project_id` still default to the group

### Requirement: Amount group is kept all-or-nothing

For `PUT /api/accounting/entries/{id}` and existing full members of `PUT /api/accounting/splits/{group_id}` and `PUT /api/accounting/entries/{id}/split`, `amount`, `original_amount`, `original_currency` and `fx_rate` SHALL form one amount group. When none of the four is sent, all four SHALL keep their stored values (and `fx_source`, re-signed if `kind` changes). When any one is sent, all four SHALL be taken from the body and validated as today.

#### Scenario: Amount group omitted keeps stored FX triple
- **GIVEN** a foreign-currency entry with stored `amount`, `original_amount`, `original_currency`, `fx_rate` and `fx_source`
- **WHEN** `PUT /api/accounting/entries/{id}` updates `name` and omits all four amount and FX fields
- **THEN** the stored amount, FX triple and `fx_source` SHALL remain unchanged with no rate lookup

#### Scenario: Partial amount group behaves as today
- **GIVEN** the same foreign-currency entry
- **WHEN** `PUT /api/accounting/entries/{id}` sends `amount` alone without `original_amount`, `original_currency` or `fx_rate`
- **THEN** `amount` SHALL take the sent value and `original_amount`, `original_currency`, `fx_rate` and `fx_source` SHALL be cleared

### Requirement: Kept values must fit the updated body

A kept value that no longer fits the updated body (such as a kept category of another kind, a kept counterparty on a kind that forbids it, a kept rule link of another account, or a kept amount/FX triple moved to an account of another currency) SHALL be refused with HTTP 422 naming that field, explaining that the field was not sent so the stored value would be kept and to send it (or `null`), and writing nothing.

#### Scenario: Category mismatch after kind change
- **GIVEN** an expense entry with an expense category
- **WHEN** `PUT /api/accounting/entries/{id}` changes `kind` to `income` and omits `category_id`
- **THEN** the response SHALL be HTTP 422 naming `category_id` with a message explaining it was not sent and to send it or `null`
- **AND** no row, link or accrual SHALL change

#### Scenario: Counterparty mismatch after kind change
- **GIVEN** a receivable entry with a counterparty
- **WHEN** `PUT /api/accounting/entries/{id}` changes `kind` to `expense` and omits `counterparty_id`
- **THEN** the response SHALL be HTTP 422 naming `counterparty_id` and nothing SHALL be written

#### Scenario: Kept FX moved to another currency
- **GIVEN** a foreign-currency entry on a TWD account
- **WHEN** `PUT /api/accounting/entries/{id}` changes `account_id` to a USD account and omits all four amount/FX fields
- **THEN** the response SHALL be HTTP 422 naming `amount` and nothing SHALL be written

### Requirement: Kept values come from locked rows and apply only to HTTP routes

On entry and transfer updates, kept values SHALL be read after the `FOR UPDATE` row lock is acquired; on split updates and conversions, kept values read before locking SHALL be verified under the locks (HTTP 409 `retry` on drift). Keeping omitted fields SHALL apply only at the HTTP boundary; payloads built in Python, MOZE CSV and backup imports, statement ingest, schedule posting and card feed SHALL remain unaffected.

#### Scenario: Concurrent write before lock is preserved
- **GIVEN** an entry being updated without `name` and `category_id`
- **WHEN** another transaction commits a new `name` and `category_id` before the update acquires its row lock
- **THEN** the update SHALL keep the values committed by that other transaction

#### Scenario: In-code payloads and import flows are unaffected
- **WHEN** a service update is called directly in Python without `keep` / `keep_omitted`, or an import, schedule posting, statement ingest or card feed runs
- **THEN** omitted optional fields SHALL keep their schema defaults and no flow SHALL invoke `omitted_keepable`
