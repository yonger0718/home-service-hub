## REMOVED Requirements

### Requirement: Stock-status badges use muted non-trend tokens

**Reason**: Its name and its only scenario ("Low-stock badge uses warning slate") describe the former slate warning; the warning colour is amber. Replaced by "Stock-status badges use the semantic colours".

**Migration**: None. The badges already use `--app-success`, `--app-warning` and `--app-danger`; only the values of those tokens change (`frontend-design-system`).

## ADDED Requirements

### Requirement: Stock-status badges use the semantic colours

Status badges SHALL use the semantic colours `--app-success`, `--app-warning`, `--app-danger` (`frontend-design-system`) — NOT trend red/green.

#### Scenario: Low-stock badge uses the warning amber
- **WHEN** an item is below its low-stock threshold but not zero
- **THEN** the badge background is `var(--app-state-warning-bg)` and text is `var(--app-warning)`
