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

### Requirement: Phone holdings PnL without the ISO code

Below 760 px the PnL amount of a foreign holding in a collapsed holdings row SHALL show the currency's symbol in place of the ISO code, by the price's rule (pence as the number followed by `p`; a currency without a symbol keeps its code), with the sign in front of the symbol. Sign, grouping, decimals, colour and the percent SHALL be unchanged. The row's accessible name SHALL keep the number and the code. A home-currency amount, the row from 760 px up and the detail panel SHALL be unchanged.

#### Scenario: A US holding's loss on a phone
- **GIVEN** a US holding whose estimated PnL is −3,318.00 USD (−6.3%)
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show `−US$3,318.00 (−6.3%)` in the loss colour and SHALL NOT show `USD`

#### Scenario: A pence gain
- **GIVEN** an LSE holding whose estimated PnL is +6,000.00 GBp
- **WHEN** `/portfolio` renders at 390 px
- **THEN** its row SHALL show `+6,000.00p`

#### Scenario: A currency without a symbol, and the home currency
- **GIVEN** a holding whose estimated PnL is +1,234.50 CHF and a home-currency holding whose estimated PnL is +$12,345
- **WHEN** `/portfolio` renders at 390 px
- **THEN** the rows SHALL show `+1,234.50 CHF` and `+$12,345`

#### Scenario: The same loss on a wide screen and in the detail panel
- **GIVEN** the US holding above
- **WHEN** `/portfolio` renders at 1440 px, or the row is expanded at 390 px
- **THEN** the row at 1440 px and the detail panel SHALL show `−3,318.00 USD`

#### Scenario: The accessible name of the PnL on a phone
- **GIVEN** the US holding and the pence holding above
- **WHEN** `/portfolio` renders at 390 px
- **THEN** each row's accessible name SHALL hold `−3,318.00 USD` and `+6,000.00 GBp`, as it does at 1440 px, and SHALL NOT hold the short amount
