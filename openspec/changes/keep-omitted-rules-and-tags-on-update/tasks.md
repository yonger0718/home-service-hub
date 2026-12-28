## 1. Service

- [x] 1.1 `PUT /entries/{id}`: keep `reward_rule_ids` and `tags` the body did not send, read from the locked row
- [x] 1.2 `PUT /transfers/{group_id}`: the out leg's links, each leg's own tags, read from the locked legs
- [x] 1.3 `PUT /splits/{group_id}` and the converted entry: existing full members keep both; new members unchanged; 409 `retry` when a kept value moved before the locks
- [x] 1.4 Kept links the update does not fit: 422 `reward_rule_ids` (splits: `members.{i}.reward_rule_ids`) asking for the field, nothing written
- [x] 1.5 Only the HTTP routes keep; payloads built in code are written as they are
- [x] 1.6 Review fix: split update and conversion judge "already attached" for kept links on the read they came from, so a lapsed link removed meanwhile answers 409 `retry`, not 422

## 2. Tests

- [x] 2.1 Per route: omitted keeps, `[]` clears, kept link of another account answers 422 and writes nothing
- [x] 2.2 Kept values are the locked row's (a change committed just before the lock); split and conversion answer `retry`
- [x] 2.3 New split member unchanged; a member that sends nothing new is not rewritten; a disabled rule's link is kept
- [x] 2.4 #509: an omitted `reward_rule_ids` saves, `[]` and another rule are refused
- [x] 2.5 Direct service calls without `keep` still write `[]`
- [x] 2.6 Disabled and expired kept link removed by another connection: split update and conversion answer `retry` and write nothing; entry and transfer updates succeed without the link

## 3. Documents

- [x] 3.1 README: the three updates; the #509 paragraph
- [x] 3.2 `guard-moze-reward-rule-swap` delta aligned

## 4. After the release

- [ ] 4.1 Assistant notes: replace the early whole-record sentence (owner-approved text, applied on the day of the deploy)
- [ ] 4.2 Archive this change once the API that carries it is live
