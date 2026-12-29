## ADDED Requirements

### Requirement: Remark on the lifetime XIRR from a setting
The portfolio service SHALL expose the optional setting `PORTFOLIO_LIFETIME_XIRR_NOTE` as `portfolio_xirr_note` (a string or `null`) on `GET /api/portfolio/summary`: on one line, trimmed, `null` when blank, cut at 200 characters with an ellipsis. The service SHALL NOT interpret the text or change any figure because of it. The text is written on the host and SHALL NOT be stored in the repository.

#### Scenario: No setting
- **WHEN** `PORTFOLIO_LIFETIME_XIRR_NOTE` is unset, empty, or only white space
- **THEN** `portfolio_xirr_note` SHALL be `null`
- **AND** every other field of the summary SHALL be as without the setting

#### Scenario: A remark is set
- **WHEN** the setting holds a sentence with leading and trailing spaces and a line break inside
- **THEN** `portfolio_xirr_note` SHALL be that sentence with the ends trimmed
- **AND** every run of white space in it, line breaks included, SHALL be one space

#### Scenario: A remark longer than the limit
- **WHEN** the setting holds 201 characters or more after trimming
- **THEN** `portfolio_xirr_note` SHALL be 200 characters long
- **AND** its last character SHALL be `…`

#### Scenario: A remark of exactly the limit
- **WHEN** the setting holds exactly 200 characters after trimming
- **THEN** `portfolio_xirr_note` SHALL be those 200 characters unchanged
