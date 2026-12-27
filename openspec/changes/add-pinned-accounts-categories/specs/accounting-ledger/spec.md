## ADDED Requirements

### Requirement: Pinned flag on accounts and categories

The `account` and `category` tables SHALL each carry `is_pinned` (BOOLEAN, NOT NULL, default false). Every account read and every category read, sub-categories included, SHALL return it. Account and category create and update requests SHALL NOT change it, and SHALL ignore an `is_pinned` key in their body. Archiving an account, and hiding, renaming or reordering a category, SHALL keep it.

#### Scenario: Default
- **WHEN** an account or a category is created
- **THEN** reading it SHALL return `is_pinned = false`

#### Scenario: Account save keeps the pin
- **GIVEN** a pinned account
- **WHEN** it is updated with a body that carries `is_pinned = false`
- **THEN** reading the account SHALL still return `is_pinned = true`

#### Scenario: Archived account keeps the pin
- **GIVEN** a pinned account
- **WHEN** it is archived
- **THEN** reading it with archived accounts included SHALL return `is_pinned = true`

#### Scenario: Hidden category keeps the pin
- **GIVEN** a pinned category
- **WHEN** it is hidden
- **THEN** reading its tree SHALL return it with `is_pinned = true`

### Requirement: Pin an account

`PUT /accounts/{id}/pin` SHALL accept exactly `{"pinned": true|false}`, set the account's `is_pinned` to that value and answer the account detail. It SHALL require the `write` scope. It SHALL change nothing else on the account; in particular it SHALL NOT set `settings_locally_edited`. An unknown account id SHALL answer 404, and any other body 422. Sending the state the account already has SHALL succeed and change nothing.

#### Scenario: Pin and unpin
- **WHEN** `PUT /accounts/{id}/pin` is sent with `{"pinned": true}` and later with `{"pinned": false}`
- **THEN** the account SHALL read `is_pinned = true` after the first request and `is_pinned = false` after the second

#### Scenario: The locally-edited flag is untouched
- **GIVEN** an account with `settings_locally_edited = false`
- **WHEN** it is pinned
- **THEN** `settings_locally_edited` SHALL still be false

#### Scenario: Read scope refused
- **WHEN** a caller holding only `read` sends `PUT /accounts/{id}/pin`
- **THEN** the API SHALL answer 403 and the account SHALL be unchanged

#### Scenario: Unknown account
- **WHEN** `PUT /accounts/{id}/pin` names an account that does not exist or was deleted
- **THEN** the API SHALL answer 404

### Requirement: Pin a category

`PUT /categories/{id}/pin` SHALL accept exactly `{"pinned": true|false}`, set `is_pinned` on that main category or sub-category and answer the category. It SHALL accept the `write` scope as well as `admin`; every other category write SHALL keep requiring `admin`. It SHALL change no other row: pinning a sub-category SHALL NOT pin its parent, and a category of another kind with the same name SHALL be unaffected. An unknown category id SHALL answer 404.

#### Scenario: Pin a sub-category
- **WHEN** `PUT /categories/{id}/pin` is sent with `{"pinned": true}` for a sub-category
- **THEN** the category tree SHALL return that sub-category with `is_pinned = true` and its parent and siblings with `is_pinned = false`

#### Scenario: Kinds are separate
- **GIVEN** an expense category and an income category with the same name
- **WHEN** the expense category is pinned
- **THEN** the income tree SHALL return its category with `is_pinned = false`

#### Scenario: Write scope pins, and only pins
- **WHEN** a caller holding `write` without `admin` sends `PUT /categories/{id}/pin`
- **THEN** the API SHALL apply it
- **AND** the same caller's `PUT /categories/{id}`, `POST /categories`, `PUT /categories/order` and `DELETE /categories/{id}` SHALL answer 403

#### Scenario: Read scope refused
- **WHEN** a caller holding only `read` sends `PUT /categories/{id}/pin`
- **THEN** the API SHALL answer 403 and the category SHALL be unchanged

### Requirement: A pin write changes one column

The two pin routes SHALL write `is_pinned` of the named row and no other column. On an account this includes `updated_at`: the row's last-modified timestamp SHALL keep the value it had before the request, on pin and on unpin alike. Every other account write SHALL keep moving `updated_at` as before.

#### Scenario: The account timestamp is untouched
- **GIVEN** an account whose `updated_at` is an earlier day
- **WHEN** it is pinned, pinned again and then unpinned
- **THEN** after each request every column of the row except `is_pinned` SHALL equal its value before the first request, `updated_at` included

#### Scenario: A category row is otherwise untouched
- **WHEN** a main category or a sub-category is pinned and then unpinned
- **THEN** after each request every column of that row except `is_pinned`, and every column of the other rows, SHALL equal its value before

### Requirement: Imports leave pins alone

A MOZE import SHALL NOT read or write `is_pinned`. Rows an import creates SHALL be unpinned. A re-import SHALL leave every account's and every category's `is_pinned` as it was, pinned or not, whether or not the account's `settings_locally_edited` is set.

#### Scenario: Re-import keeps a pin
- **GIVEN** an imported account, a main category and a sub-category that the owner pinned
- **WHEN** the MOZE backup is imported again and overwrites the account's settings
- **THEN** all three SHALL still have `is_pinned = true`

#### Scenario: Re-import pins nothing
- **GIVEN** imported rows that are not pinned
- **WHEN** the MOZE backup is imported again
- **THEN** they SHALL still have `is_pinned = false`
