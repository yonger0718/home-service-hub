## MODIFIED Requirements

### Requirement: Stock-status badges use muted non-trend tokens

Status badges SHALL use the semantic colours `--app-success`, `--app-warning`, `--app-danger` (`frontend-design-system`) — NOT trend red/green.

#### Scenario: Low-stock badge uses warning slate
- **WHEN** an item is below its low-stock threshold but not zero
- **THEN** the badge background is `var(--app-state-warning-bg)` and text is `var(--app-warning)`
