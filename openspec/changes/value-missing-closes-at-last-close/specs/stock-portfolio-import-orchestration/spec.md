## ADDED Requirements

### Requirement: Networth step detail carries the replay's valuation notes

The `networth_backfill` step of the post-import chain SHALL put the replay's valuation notes into its step detail, so that `GET /api/portfolio/imports/recalc/status` shows which holdings a replay valued at an earlier close or could not value. The notes are informational: they SHALL NOT change the step's status.

#### Scenario: Notes of a replay that carried a close
- **WHEN** the chain's replay valued a held symbol at an earlier close
- **THEN** the step detail's `carried_prices` lists it as the replay reported it, next to `market_closed_carries`, `unpriced` and `missing_fx`, and the step's status is `"ok"` when the replay had no errors

#### Scenario: The detail is bounded like the endpoint's answer
- **WHEN** the replay found more than 1000 runs for a list
- **THEN** the step detail holds the 1000 earliest runs of that list, `valuation_notes_total` with the number of runs per list and `valuation_notes_truncated` naming the list

#### Scenario: Short-circuited step has empty notes
- **WHEN** the active-date set is empty and the networth step skips both phases
- **THEN** the step detail holds `carried_prices: []`, `market_closed_carries: 0`, `unpriced: []` and `missing_fx: []`, `valuation_notes_total` with 0 for each list and `valuation_notes_truncated: []`
