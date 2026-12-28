## ADDED Requirements

### Requirement: Phone holdings price without the ISO code

Below 760 px the price in a collapsed holdings row of a foreign holding SHALL show the currency's symbol and the number without the ISO code; pence (GBp) SHALL read as the number followed by `p`. A currency that has no symbol SHALL keep its code. The short price SHALL be hidden from assistive technology and the row's accessible name SHALL keep the number and the code. A home-currency price, the row from 760 px up and the detail panel SHALL be unchanged.

#### Scenario: A US holding on a phone
- **GIVEN** a US holding whose native close is 412.35 USD
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show `US$412.35` and SHALL NOT show `USD`

#### Scenario: Pence
- **GIVEN** an LSE holding whose native close is 8050 GBp
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show `8050.0000p`

#### Scenario: A currency without a symbol
- **GIVEN** a foreign holding priced in a currency the symbol table does not hold
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show the number followed by the code

#### Scenario: The same holding on a wide screen
- **GIVEN** the US holding above
- **WHEN** `/portfolio` renders at 1440 px
- **THEN** its row SHALL show `412.35 USD`

#### Scenario: The detail panel on a phone
- **GIVEN** the US holding above, expanded
- **WHEN** `/portfolio` renders at 390 px
- **THEN** the detail panel's amounts SHALL keep the code

#### Scenario: The row's accessible name on a phone
- **GIVEN** the US holding and the pence holding above
- **WHEN** `/portfolio` renders at 390 px
- **THEN** each row's accessible name SHALL hold `412.35 USD` and `8050.0000 GBp`, as it does at 1440 px, and SHALL NOT hold the short price
- **AND** at 1440 px the price SHALL appear in the row once
