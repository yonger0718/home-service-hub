## ADDED Requirements

### Requirement: Merging existing entries into a split

`POST /splits/merge` SHALL put 2 to 50 distinct existing top-level entries into one new `entry_group` of kind `split` and answer HTTP 201 with `group_id`, `member_ids` (ascending), the group's `name`, `merchant` and `description`, and `released_matches`. The entries MAY be on different accounts. An omitted `name` or `merchant` SHALL take the lowest-id entry's; an omitted `description` SHALL be null.

#### Scenario: Two entries merged
- **GIVEN** two ungrouped expenses of one day on two accounts in one currency
- **WHEN** they are merged
- **THEN** both SHALL carry the new group's id
- **AND** the group SHALL carry the name and merchant of the entry with the lower id

#### Scenario: Group fields given
- **WHEN** a merge carries `name`, `merchant` and `description`
- **THEN** the new group SHALL carry exactly those values

#### Scenario: Too few, too many, repeated
- **WHEN** a merge names 1 entry, 51 entries, or one entry twice
- **THEN** the answer SHALL be HTTP 422 and nothing SHALL be written

#### Scenario: Unknown entry
- **WHEN** a merge names an id that is no entry
- **THEN** the answer SHALL be HTTP 404

### Requirement: What a merge and a release write

A merge SHALL write `group_id` on its members and one `entry_group` row, and nothing else. A release SHALL clear `group_id` on the members, delete the `entry_group` row, write the fill of the next requirement, and nothing else. Neither SHALL delete an entry or change an amount, date, account, category, project, description, reward rule link, reward accrual, reward entry, e-invoice link or child entry.

#### Scenario: Rewards untouched
- **GIVEN** two purchases with reward rule links and accruals, one with a reward entry booked for it
- **WHEN** they are merged and the group is released
- **THEN** every rule link, accrual and reward entry SHALL be as before

#### Scenario: Children and settlements stay
- **GIVEN** an entry with a fee child and a receivable with a settlement
- **WHEN** the two are merged
- **THEN** the child and the settlement SHALL carry no group id and SHALL be unchanged

#### Scenario: E-invoice on a member stays
- **GIVEN** a group one of whose members has an e-invoice linked to it
- **WHEN** the group is released
- **THEN** the link SHALL still point at that member

### Requirement: A release fills blank member names and merchants

A release SHALL copy the group's `name` onto each member whose `name` is null or only spaces, and the group's `merchant` likewise, when the group's value is not blank: while grouped, such a member is reported, found and titled by the group's. It SHALL NOT overwrite a non-blank value and SHALL NOT copy `description`. The answer SHALL list each member written in `filled` (`entry_id`, `fields`). A later merge SHALL NOT blank the values again.

#### Scenario: Blank name and blank merchant
- **GIVEN** a group with a name and a merchant, one member whose name is spaces and one member without a merchant
- **WHEN** it is released
- **THEN** `filled` SHALL list the first with `name` and the second with `merchant`
- **AND** no other column of a member SHALL differ except `group_id`

#### Scenario: Nothing to fill
- **GIVEN** a group without a name and a merchant
- **WHEN** it is released
- **THEN** `filled` SHALL be empty and no member SHALL get a name or a merchant

#### Scenario: Description
- **GIVEN** a group with a description
- **WHEN** it is released
- **THEN** the answer SHALL carry the description and no member's `description` SHALL change

### Requirement: Merge refusals

A merge SHALL answer HTTP 409 and write nothing when an entry is already in a group (`already_grouped`), or (`not_mergeable: <reason>`) is a fee / discount child (`child`), a transfer leg (`transfer`), of a kind the entry form cannot write (`kind`), posted by a schedule or listed by a posted period (`scheduled`), or when the entries are in more than one currency (`currency`) or their entry dates lie more than 7 days apart (`date_span`).

#### Scenario: Already grouped
- **WHEN** a merge names a member of an existing group
- **THEN** the answer SHALL be 409 `already_grouped`

#### Scenario: System entry
- **WHEN** a merge names a reward, interest, fee or balance adjustment entry
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `kind`

#### Scenario: Transfer leg
- **WHEN** a merge names one leg of a transfer
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `transfer`

#### Scenario: Scheduled entry
- **WHEN** a merge names an entry a posted schedule period lists
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `scheduled`

#### Scenario: Two currencies
- **WHEN** a merge names a TWD entry and a USD entry
- **THEN** the answer SHALL be 409 `not_mergeable` with reason `currency`

#### Scenario: Seven days and eight days
- **WHEN** two entries dated 7 days apart are merged
- **THEN** the merge SHALL succeed
- **AND** two entries dated 8 days apart SHALL answer 409 `not_mergeable` with reason `date_span`

### Requirement: Releasing a split

`POST /splits/{group_id}/release` SHALL take every member out of a `split` group, delete the group row and answer HTTP 200 with the former `group_id`, `member_ids` (ascending), `name`, `merchant`, `description`, `remergeable`, `filled` and `released_matches`. A merge of those members with those three fields SHALL build an equal group under a new id. `remergeable` SHALL be false when that merge would be refused for currency, date span or member count.

#### Scenario: Split built by the form
- **GIVEN** a split of two members made by `POST /splits`, one member without a name or merchant
- **WHEN** it is released
- **THEN** both members and every child SHALL still exist with no group id
- **AND** the member without a name or merchant SHALL carry the group's

#### Scenario: Merge, release, merge
- **GIVEN** two entries merged and then released
- **WHEN** they are merged again with the fields the release answered
- **THEN** every entry SHALL be as after the first merge except for the group id

#### Scenario: Group that a merge would refuse
- **GIVEN** an imported split whose two members are in different currencies
- **WHEN** it is released
- **THEN** the release SHALL succeed and `remergeable` SHALL be false

### Requirement: Release refusals

A release SHALL answer HTTP 404 for an unknown group and for a group of kind `installment` or `reward_claim`. It SHALL answer HTTP 409 and write nothing for a group a posted schedule period lists (`group_scheduled`), a group holding a transfer leg, a child or an entry of a kind the entry form cannot write (`not_releasable: <reason>`), and a group an e-invoice is linked to (`invoice_linked`, a JSON detail with `group_id`, `invoice_id` and `how`).

#### Scenario: Installment group
- **WHEN** an installment group is released
- **THEN** the answer SHALL be 404 and the group SHALL be unchanged

#### Scenario: Imported group with a reward entry
- **GIVEN** an imported split holding a purchase and the reward entry booked for it
- **WHEN** it is released
- **THEN** the answer SHALL be 409 `not_releasable` with reason `kind`

#### Scenario: E-invoice on the group
- **GIVEN** a split an e-invoice is linked to
- **WHEN** it is released
- **THEN** the answer SHALL be 409 `invoice_linked` naming the invoice
- **AND** after the invoice is unlinked the release SHALL succeed

### Requirement: Owner and policy statement matches block merge and release

Both routes SHALL answer HTTP 409 `statement_matched` and write nothing when a statement line matched to a named entry, to a fee / discount child of one, or (release) to the group holds a match the owner or the policy made (`match_kind` `manual` or `agent`, or held by an applied reconciliation action). The confirmation SHALL NOT change this. The JSON detail SHALL carry `matches` (`entry_id`, `group_id`, `account_id`, `statement_id`, `line_id`, `action_id`), `also_automatic` and `how`.

#### Scenario: Match made by an owner action
- **GIVEN** a split the reconciliation action `group_entries` built and matched to a line
- **WHEN** it is released, with or without `release_matches=true`
- **THEN** the answer SHALL be 409 `statement_matched` with that action's id on every match
- **AND** `how` SHALL name `POST /reconciliation/actions/{action_id}/revert` and 提醒中心 › 待處理 › 已處理 › 撤銷

#### Scenario: Owner match beside an automatic one
- **GIVEN** two entries, one matched by the reconciliation run and one matched by the owner
- **WHEN** they are merged with `release_matches=true`
- **THEN** the answer SHALL be 409 `statement_matched` naming the owner's match with `also_automatic` 1
- **AND** no match SHALL be released

#### Scenario: Owner match with no action on record
- **GIVEN** an entry holding a `manual` match that no applied action holds
- **WHEN** it is named in a merge
- **THEN** the match SHALL carry `action_id` null and `how` SHALL say that no route or screen releases it

### Requirement: Automatic statement matches are previewed first

When every match in the way is the reconciliation run's own (`match_kind` `auto`, held by no applied action) and the call carries no confirmation, both routes SHALL answer HTTP 409 `matches_unconfirmed` and write nothing. The JSON detail SHALL carry `count`, `matches` (one per statement line: `statement_id`, `account_id`, `statement_date`, `line_id`, `line_date`, `amount`, `currency`, `group_level`, `back_to_inbox`, `rows`), `rematch_may_differ` (true), `back_to_inbox` (a count) and `confirm`.

#### Scenario: Entry the run matched
- **GIVEN** an entry the reconciliation run matched to a statement line by itself
- **WHEN** it is named in a merge without the confirmation
- **THEN** the answer SHALL be 409 `matches_unconfirmed` with `count` 1, the statement's date, the line's date, amount and currency
- **AND** every match SHALL stay active

#### Scenario: Group printed as one line
- **GIVEN** a split of two members that a live statement prints as one line the run matched to the group
- **WHEN** it is released without the confirmation
- **THEN** that match SHALL carry `group_level` true and `back_to_inbox` true, with both members in `rows`

#### Scenario: Matched child
- **GIVEN** an entry whose fee child the run matched to a statement line
- **WHEN** the entry is named in a merge without the confirmation
- **THEN** the preview SHALL list the child's match

#### Scenario: Historical statement
- **GIVEN** a group-level match on a statement before the account's live date
- **WHEN** the group is released without the confirmation
- **THEN** the match SHALL carry `back_to_inbox` false

### Requirement: The preview marks a line the inbox cannot offer to regroup

Each previewed match SHALL carry `no_group_hint`, and the detail its count. It SHALL be true for a `back_to_inbox` match whose records are not 2 or 3, are not on one account and one entry date, or include one with a fee / discount child: the inbox's group hint lists no such set, so the line may return as a plain bank-only case that an owner rule may answer by recording a new entry. False SHALL mean only that the records have the shape the hint needs, not that a hint will appear.

#### Scenario: Two records of one day
- **GIVEN** a group of two records of one account and one day that a live statement prints as one line
- **WHEN** it is released without the confirmation
- **THEN** the match SHALL carry `no_group_hint` false and the count SHALL be 0

#### Scenario: Four records, two days, a fee child
- **GIVEN** such a group with four members, or with members on two entry dates, or with a member that has a fee child
- **WHEN** it is released without the confirmation
- **THEN** the match SHALL carry `no_group_hint` true and the count SHALL be 1

### Requirement: Confirmed merge and release free automatic matches in one transaction

With `release_matches=true` and the preview's `confirm_token` both routes SHALL release exactly the previewed automatic matches and write the group in one transaction; any failure SHALL leave nothing written. Each released line's coverage rows SHALL go `stale` and its statement SHALL be flagged `needs_recheck` and recounted; no reconciliation run SHALL start in the request. The answer SHALL list `released_matches`; the API log SHALL get one line per released row, ids and caller label only.

#### Scenario: Confirmed merge
- **GIVEN** an entry the run matched to a statement line
- **WHEN** it is merged with `release_matches=true` and the `confirm_token` its preview carried
- **THEN** the merge SHALL succeed, the match SHALL be stale and the statement SHALL be flagged for the next run
- **AND** `released_matches` SHALL name the entry, the account, the statement and the line

#### Scenario: Next run after a confirmed merge
- **GIVEN** a confirmed merge that released a member's match
- **WHEN** the statement is reconciled
- **THEN** the line SHALL be matched to that member again and no new case SHALL open

#### Scenario: Next run after a confirmed release of a group printed as one line
- **GIVEN** a confirmed release of a group a live statement printed as one line
- **WHEN** the statement is reconciled
- **THEN** the line SHALL have no match and one open `line_unmatched` case
- **AND** each former member SHALL have an open `entry_unmatched` case

#### Scenario: Failure after the matches were released
- **WHEN** a confirmed merge or release fails after its matches went stale, before or after the group write
- **THEN** every match SHALL be active, every group SHALL be as before and no statement SHALL be flagged

#### Scenario: Preview out of date
- **GIVEN** a preview that listed one match
- **WHEN** another automatic match was made before the confirmed call
- **THEN** the confirmed call SHALL release nothing and answer 409 `matches_unconfirmed` with both and `changed` true
- **AND** had the new match been the owner's, it SHALL answer 409 `statement_matched` and release nothing

#### Scenario: Log line
- **WHEN** a confirmed release frees a line matched to two members
- **THEN** the API log SHALL hold two `statement match released` lines carrying entry, group, statement and line ids and the caller's label, and no amount or name

### Requirement: A preview carries the code of its list

Every `matches_unconfirmed` detail, and `matches` of the release preview, SHALL carry `confirm_token`: the SHA-256, as 64 lowercase hex characters, of the operation, its target (merge: the entry ids; release: the group id), the coverage rows that would be released and, for a release, `would_fill`. The code is a consistency check: it SHALL need no secret and SHALL grant nothing, the routes being the owner's.

#### Scenario: One state, one code
- **GIVEN** a split with an automatic match in the way
- **WHEN** its release preview is read three times and its release is called twice without the confirmation
- **THEN** all five SHALL carry the same `confirm_token`
- **AND** that code SHALL confirm the release

#### Scenario: Code of another operation
- **WHEN** a merge is confirmed with the code of a release, of another set of entries or of another list
- **THEN** it SHALL answer 409 `matches_unconfirmed` and write nothing

### Requirement: A confirmation releases the list it names or nothing

Under its locks, after the last read of the matches, a call with `release_matches=true` SHALL compare its `confirm_token` with the code of what it would release. A missing code, a value that is not a code, or another code SHALL write and release nothing and answer 409 `matches_unconfirmed` with the list as it is, its code and `changed` true, also when that list is empty. `confirm_token` without `release_matches=true` SHALL be ignored.

#### Scenario: The previewed list
- **WHEN** a merge or a release is confirmed with the code its preview carried and nothing changed
- **THEN** `released_matches` SHALL be exactly the previewed rows and every other match SHALL stay active

#### Scenario: No code or a wrong one
- **WHEN** the confirming call carries no code, an empty one, text that is not a code, or the right code in upper case, cut short or padded
- **THEN** the answer SHALL be 409 `matches_unconfirmed` equal to the preview but for `changed` true
- **AND** no statement but SELECTs SHALL have been sent

#### Scenario: Match replaced
- **GIVEN** a preview that listed one match
- **WHEN** that match is replaced by another automatic match before the confirmation
- **THEN** nothing SHALL be released and the answer SHALL list the new match with a new code and `changed` true

#### Scenario: Match added
- **WHEN** one more automatic match lands before the confirmation, also while the confirming call waits for a lock on a statement it already holds
- **THEN** nothing SHALL be released, not even the previewed match, and the answer SHALL list both

#### Scenario: Matches gone
- **WHEN** the previewed match is released by something else before the confirmation
- **THEN** the answer SHALL be 409 `matches_unconfirmed` with `count` 0, no match and `changed` true
- **AND** the call with that code, or the plain call, SHALL go through with nothing released

#### Scenario: Fill changed
- **WHEN** a member the release would have filled gets a name before the confirmation
- **THEN** the release SHALL answer 409 `matches_unconfirmed` with `changed` true and the members it would fill now

#### Scenario: Nothing in the way and no code
- **WHEN** a merge or a release no match stands in the way of is called with `release_matches=true` and no code
- **THEN** it SHALL write nothing and answer the empty list with its code

### Requirement: A released match is not restored by the reverse action

A release after a confirmed merge, and a merge after a confirmed release, SHALL restore the group and SHALL NOT restore a released match. Only a later reconciliation run SHALL match those lines, from the ledger as it then is.

#### Scenario: Release, merge again, run
- **GIVEN** a confirmed release of a group printed as one line
- **WHEN** its members are merged again
- **THEN** the line SHALL still have no match
- **AND** after the statement is reconciled the line SHALL be matched to the new group

### Requirement: Merge and release locks, cutover lock and scope

Both routes SHALL refuse an imported entry or group before the cutover with 409 `locked_until_cutover`, and SHALL need the scope of the requirement "Merge and release are the owner's". A merge SHALL lock its entries in one `SELECT … FOR UPDATE` by ascending id and run every refusal again under the locks; a release SHALL lock the group row, then its entries, and answer 409 `retry` when the member set changed since its unlocked read. An entry deleted while a merge waited SHALL answer 409 `retry`.

#### Scenario: Two merges of one entry
- **WHEN** two merges that share an entry run at the same time
- **THEN** one SHALL succeed and the other SHALL answer 409 `already_grouped`

#### Scenario: Match committed while the merge waited
- **WHEN** an automatic statement match of an entry commits while an unconfirmed merge waits for that entry's lock
- **THEN** the merge SHALL answer 409 `matches_unconfirmed`

#### Scenario: Member deleted before the release locks
- **WHEN** a member is deleted while a release waits for the group lock
- **THEN** the release SHALL answer 409 `retry`

#### Scenario: Read scope
- **WHEN** a caller holding only `read` calls either route
- **THEN** the answer SHALL be 403

### Requirement: Merge and release are the owner's

In this first version `POST /splits/merge` and `POST /splits/{group_id}/release`, with or without `release_matches=true`, SHALL need the `admin` scope beside `write`, or `legacy` (the app's token). Any other token SHALL get HTTP 403 before the body is read, whatever the body is, and before any row is read, locked or written. If the routes are later opened to an agent token, the plain merge and release that touch no statement match SHALL be opened first.

#### Scenario: Agent token
- **GIVEN** a token holding `read`, `propose` and `write`
- **WHEN** it calls the merge or the release, with or without `release_matches=true`
- **THEN** each answer SHALL be 403
- **AND** no statement SHALL reach the database

#### Scenario: Invalid body from an agent token
- **WHEN** such a token sends a merge whose body is not valid
- **THEN** the answer SHALL be 403, not 422

#### Scenario: Unreadable body from a token without the scope
- **WHEN** a token without `admin`, or with `admin` and without `write`, sends either route a body that is cut off, empty, absent, not JSON or not text
- **THEN** the answer SHALL be 403 `scope`, not 400 or 422, and no statement SHALL reach the database
- **AND** the app's token sending the same merge SHALL be told 422 (400 for bytes that are no text)

#### Scenario: Agent token with the owner's code
- **WHEN** a token holding `read`, `propose` and `write` confirms with the very `confirm_token` the owner's preview carries
- **THEN** the answer SHALL be 403 and no statement SHALL reach the database

#### Scenario: App and admin tokens
- **WHEN** a `legacy` token, or one holding `read`, `write` and `admin`, calls either route
- **THEN** the call SHALL run as specified

### Requirement: Release preview

`GET /splits/{group_id}/release-preview` (`read`) SHALL answer what the release would do, without a lock and without a write: `group_id`, `member_ids`, `name`, `merchant`, `description`, `remergeable`, `would_fill` and `matches` (null, or the detail a 409 `matches_unconfirmed` of the release carries). Every other refusal of the release SHALL answer here with the same status and message. It SHALL be read in one snapshot: the answer SHALL be the committed state at one moment.

#### Scenario: Nothing in the way
- **GIVEN** a split no statement line is matched to
- **WHEN** its preview is read
- **THEN** `matches` SHALL be null
- **AND** only SELECT statements without a row lock SHALL have been sent

#### Scenario: Automatic match in the way
- **GIVEN** a split with a line the run matched to it or to a member
- **WHEN** its preview is read and the release is then confirmed with nothing changed in between
- **THEN** `matches` SHALL equal the detail of the unconfirmed release
- **AND** the release's `released_matches` SHALL be the previewed rows

#### Scenario: Refusals
- **WHEN** the preview is read for an unknown group, another group kind, a scheduled group, a group with a transfer leg, an e-invoice on the group, an imported group before the cutover, or a match the owner made
- **THEN** the status and the message SHALL be those of the release

#### Scenario: Reader tokens
- **WHEN** a token holding `read` reads the preview, also one the release refuses with 403
- **THEN** the answer SHALL be 200

#### Scenario: Released meanwhile
- **WHEN** the group is released by another request while the preview is being read
- **THEN** the preview SHALL answer 200 with the group as it was before that release
- **AND** the next preview SHALL answer 404

#### Scenario: Rewritten meanwhile
- **WHEN** another request commits a new group name and a name on a blank member, keeping the member ids, after the preview read the group row and before it reads the members
- **THEN** the preview SHALL answer the old name with the members as they were before, and the next preview the new state

#### Scenario: Match made meanwhile
- **WHEN** a reconcile commits a match of the group while the preview is being read
- **THEN** the preview SHALL answer `matches` null, and the next preview SHALL list the match

#### Scenario: Snapshot settings
- **WHEN** the connection a preview used serves the next request
- **THEN** it SHALL be at read committed and writable
- **AND** a preview on a session whose transaction had already begun at read committed SHALL answer 409 `retry`

### Requirement: The preview lists the members a release would fill

`would_fill` SHALL list, by ascending entry id, each member whose blank `name` or `merchant` the release would fill, as `{entry_id, fields}` with `fields` out of `name`, `merchant` in that order. The detail of a 409 `matches_unconfirmed` SHALL carry the same list for a release and an empty list for a merge. With nothing changed in between, the release's `filled` SHALL equal it.

#### Scenario: Blank name, missing merchant, both
- **GIVEN** a named split with a member whose name is spaces, one without a merchant and one with neither
- **WHEN** its preview is read
- **THEN** `would_fill` SHALL list the three with `["name"]`, `["merchant"]` and `["name", "merchant"]`
- **AND** the release SHALL answer the same list as `filled`

#### Scenario: Group without a name
- **WHEN** the preview of a split with no name and a blank merchant is read
- **THEN** `would_fill` SHALL be empty

#### Scenario: Merge
- **WHEN** a merge answers 409 `matches_unconfirmed`
- **THEN** its `would_fill` SHALL be empty

### Requirement: The preview states the statement's status and matches outside its period

Each previewed match SHALL carry `statement_status` (`open` or `reconciled`) and `outside_period` (a matched record is posted outside the statement's period); the detail SHALL carry `confirmed_statements` (distinct `reconciled` statements) and the count `outside_period`.

#### Scenario: Confirmed statement
- **GIVEN** a split whose two members a statement the owner confirmed prints as two lines
- **WHEN** its preview is read
- **THEN** both matches SHALL carry `statement_status` `reconciled` and `confirmed_statements` SHALL be 1

#### Scenario: Record posted after the period end
- **GIVEN** a member posted the day after the period end, matched to a line of that statement
- **WHEN** the preview is read
- **THEN** that match SHALL carry `outside_period` true and the count SHALL be 1

### Requirement: The merge preview marks a line that will read as the new group

For a merge each previewed match SHALL carry `reads_as_group`, and the detail its count; for a release both SHALL be false and 0. It SHALL be true when a released line of the same statement is within the matcher's near tolerance of the merged entries' total, for a line matched to those entries that is not a fee, interest, reward or refund line and is not exactly that total. Such a line SHALL NOT be matched to its record again by the next run. False SHALL NOT promise a match.

#### Scenario: Small record added to a matched one
- **GIVEN** a 990 record the run matched to a 990 line, and a 40 record
- **WHEN** they are merged without the confirmation
- **THEN** the match SHALL carry `reads_as_group` true and the count SHALL be 1
- **AND** after the confirmed merge and the next run the line SHALL have no match

#### Scenario: Larger record added
- **GIVEN** the same 990 record and a 150 record
- **WHEN** they are merged with the confirmation and the next run has finished
- **THEN** the preview SHALL have carried `reads_as_group` false and the line SHALL be matched to the 990 record again

#### Scenario: Both records matched
- **GIVEN** a 990 and a 40 record, each matched to its own line of one statement
- **WHEN** they are merged without the confirmation
- **THEN** both matches SHALL carry `reads_as_group` true

#### Scenario: Line equal to the total
- **GIVEN** a 500 record matched to a 500 line, a 20 record and a 20 refund record
- **WHEN** they are merged with the confirmation and the next run has finished
- **THEN** the preview SHALL have carried `reads_as_group` false and the line SHALL be matched to the group

### Requirement: A released match leaves the statement's status and bill figures

Releasing a match SHALL NOT change the statement's `status`, total, due date or open cases, nor the account's period summary (charges, statement total, balance). It SHALL flag `needs_recheck` and lower `matched_count`. The next run SHALL clear the flag and MAY open a case; the status SHALL stay as it was. Only the balance gap reads matches: it SHALL differ only for a match outside the period, until the line is matched again.

#### Scenario: Confirmed statement, members printed alone
- **GIVEN** a confirmed statement that prints both members of a split alone
- **WHEN** the split is released with the confirmation
- **THEN** the status SHALL stay `reconciled`, the flag SHALL be set and `matched_count` SHALL be 0
- **AND** the period summary and the balance gap SHALL be unchanged
- **AND** after the next run the statement row SHALL be as before the release

#### Scenario: Confirmed statement, group printed as one line
- **GIVEN** a confirmed statement that prints a split as one line
- **WHEN** the split is released with the confirmation and the next run has finished
- **THEN** the status SHALL still be `reconciled`, with open cases, and the total and the period summary SHALL be unchanged

#### Scenario: Match outside the period
- **GIVEN** a matched member posted after the period end
- **WHEN** its match is released
- **THEN** the statement's balance gap SHALL differ by that record's amount until the next run matches the line again

### Requirement: Matches the portfolio feed stands behind are not released

Both routes and the preview SHALL answer 409 `settlement_matched`, with or without the confirmation, and release nothing, when an automatic match in the way is on a settlement or dividend line of a bank statement of an account with a settlement source (`reason` `settlement_line`, `dividend_line`), or its record would without the match be the owner twin of a booked dividend (`dividend_twin`). The JSON detail SHALL carry `matches` (ids and `reason`) and `how`.

#### Scenario: Group recorded for a settlement line
- **GIVEN** a split of two records that the run matched to a settlement line of such an account
- **WHEN** it is released, with or without the confirmation, or its preview is read
- **THEN** each answer SHALL be 409 `settlement_matched` naming both records with `reason` `settlement_line`
- **AND** nothing SHALL be written

#### Scenario: Merge of a record matched to a settlement or dividend line
- **WHEN** a record the run matched to such a line is named in a merge
- **THEN** the answer SHALL be 409 `settlement_matched` with `reason` `settlement_line` or `dividend_line`

#### Scenario: Ordinary line of the same account
- **GIVEN** a split whose member the run matched to a purchase line of such an account
- **WHEN** it is released with the confirmation
- **THEN** the release SHALL go through and the next run SHALL match the line again

#### Scenario: Record beside a booked dividend
- **GIVEN** an owner income matched to its own line, and a dividend of the same amount booked from the feed two days later
- **WHEN** that income is named in a merge
- **THEN** the answer SHALL be 409 `settlement_matched` with `reason` `dividend_twin`

### Requirement: Confirmed calls hold the statements of the matches they release

A confirmed call that has matches to release SHALL take the statement rows of those matches `FOR UPDATE` without waiting, in ascending id order, before any group or entry lock, and SHALL answer 409 `retry` when one is held. A match it finds under its entry locks on a statement it does not hold is not in the list it confirmed: it SHALL release nothing and answer as the requirement "A confirmation releases the list it names or nothing" says.

#### Scenario: Statement being reconciled
- **WHEN** a confirmed merge needs a statement row another transaction holds
- **THEN** it SHALL answer 409 `retry` at once and write nothing
- **AND** the unconfirmed call SHALL still answer the preview

#### Scenario: Match on another statement while a confirmed merge waited
- **WHEN** a match on a statement the confirmed merge did not lock commits while it waits for an entry
- **THEN** the merge SHALL answer 409 `matches_unconfirmed` with both matches and `changed` true, and release nothing

### Requirement: Merge and release lock the children of their entries

After its entries and before the read of the matches that decides the call, each route SHALL lock the fee / discount children of those entries in one `SELECT … FOR UPDATE` by ascending id, confirmed or not. A match that commits while the call waits SHALL be previewed (409 `matches_unconfirmed`, `changed` true for a confirming call) or refused (`statement_matched`), never released. No call SHALL succeed while an active match its answer does not name stays on its entries or their children.

#### Scenario: Reconcile claims a fee child while a confirmed merge waits
- **GIVEN** an entry one statement matched, with a fee child a later statement prints
- **WHEN** the later statement's reconcile has claimed the child and commits while a confirmed merge of the entry waits
- **THEN** the merge SHALL answer 409 `matches_unconfirmed` with both matches and `changed` true, and write nothing
- **AND** the call confirming that list SHALL release both matches and name both

#### Scenario: Late match on a statement the call holds
- **WHEN** an automatic match on a child or a member commits while a confirmed merge or release waits, on a statement the call already holds
- **THEN** the call SHALL release nothing and answer 409 `matches_unconfirmed` listing it with the others, `changed` true
- **AND** the call confirming that list SHALL release all of them and name them in `released_matches`

#### Scenario: Late match and no confirmation
- **WHEN** an automatic match on a child or a member commits while an unconfirmed merge or release waits
- **THEN** the call SHALL answer 409 `matches_unconfirmed` listing that match

#### Scenario: Late owner match
- **WHEN** a match the owner made on a child or a member commits while a confirmed merge or release waits
- **THEN** the call SHALL answer 409 `statement_matched` and release nothing

#### Scenario: Reconcile after the merge took the child
- **WHEN** a statement's reconcile needs a fee child an uncommitted merge holds
- **THEN** the reconcile SHALL answer `reconcile_busy` without waiting and claim nothing

### Requirement: Reconciliation group action after a release by hand

A split the reconciliation action `group_entries` built SHALL be released only by reverting that action while its statement match is active. When the match is no longer active and the group was released by `POST /splits/{group_id}/release`, a later revert of that action SHALL answer HTTP 409 `snapshot_conflict`, SHALL write nothing and SHALL leave the action applied.

#### Scenario: Revert after a release by hand
- **GIVEN** an applied `group_entries` action whose match was released and whose group was then released by hand
- **WHEN** the action is reverted
- **THEN** the answer SHALL be 409 `snapshot_conflict` and the entries SHALL stay ungrouped
