## Why

Issue #253: with a comparison, the day rows of a report pair with the comparison window's days by position, not by calendar date. Around Feb 29, and between months of different length, this gives pairings a reader would not guess: in a range that starts before Feb 29, every day after it meets the day one later (or one earlier) of the other year, and the days past the shorter window have no counterpart. The spec states the rule in one general scenario ("Time buckets pair by position") and says nothing about these cases.

Owner ruling 2026-12-27: option 1 of the issue. Keep the behaviour, write it into the spec, close the issue. Pairing by calendar date (option 2) is not done.

## What Changes

- Spec only. One added requirement in `accounting-reports`, "Day rows compare by position", with scenarios for: a requested range holding Feb 29, a comparison window holding Feb 29, a range starting or ending on Feb 29, months of different length in both directions, a period to date, a range not starting on the 1st, and what a day row is named.
- Tests that pin each of those cases, in `tests/integration/reports/test_breakdown_api.py`. Before this change only the plain case (same dates a year apart, no leap day) was tested.
- No application code changes; no response changes.

One correction to the issue's wording: the comparison is a parameter of `GET /reports/breakdown` (with `group_by=day`), not of `GET /reports/trend`, which takes no `compare`. The code the issue points at (`_bucket_keys`) is used by the breakdown's comparison.

## Impact

- Spec: `accounting-reports` (one added requirement).
- Code: none. Tests: six added to `services/accounting-service/tests/integration/reports/test_breakdown_api.py`.
