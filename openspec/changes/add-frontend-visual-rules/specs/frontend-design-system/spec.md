## ADDED Requirements

### Requirement: 視覺規則：與既有規格的優先順序

Where a rule of 視覺規則 disagrees with an existing requirement of this spec or with an owner ruling recorded in a change's design, the existing requirement or the ruling SHALL win.

#### Scenario: Existing requirement or owner ruling wins
- **GIVEN** a component using an allowlisted radius literal from `Token conformance for type size and radius` that the radius rule alone would reject
- **WHEN** the rules are applied together
- **THEN** the existing requirement and owner ruling SHALL win and the allowlisted literal SHALL be kept

### Requirement: 視覺規則：圓角與形狀

A radius SHALL come from a `--radius-*` token or be a literal on the radius allowlist of `Token conformance for type size and radius`; like components SHALL share one radius. Nested surfaces SHALL take the `--radius-*` step nearest outer minus gap only where that value is a step (≥ 8 px); below 8 px, keep `--radius-sm` or an allowlisted literal. Controls use `--radius-ctl`; `--radius-pill` is for pill tags, badges, switch and progress tracks and icon-only round buttons.

#### Scenario: Nested radius
- **GIVEN** a 20 px card (`--radius-xl`) holding a panel inset by 4 px
- **WHEN** the panel's radius is chosen
- **THEN** it SHALL be `--radius-lg` (16 px, the step nearest to 20 − 4), and not a literal

#### Scenario: Nested radius below the smallest step
- **GIVEN** an 8 px outer surface (`--radius-sm`) holding an inner surface inset by a 4 px gap
- **WHEN** the inner radius is chosen
- **THEN** the result below 8 px SHALL NOT force leaving the scale or adding a `--radius-*` step, and the inner surface SHALL keep `--radius-sm` or an allowlisted literal

#### Scenario: Allowlisted radius literal
- **GIVEN** a segmented track whose inner key uses `7px`, which is on the radius allowlist of `Token conformance for type size and radius`
- **WHEN** the radius rule is checked
- **THEN** the `7px` inner key SHALL stay and SHALL NOT be treated as a violation

#### Scenario: Pill and control radius
- **WHEN** a text button, an input and a count badge are styled
- **THEN** the button and the input SHALL use `--radius-ctl` and the badge MAY use `--radius-pill`

#### Scenario: Handoff pill controls and radii kept
- **WHEN** existing pill-shaped filter and action buttons, `sub-nav` chips or `stepper` are checked
- **THEN** they SHALL keep their handoff shape and radii and SHALL NOT be treated as violations (膠囊形篩選鈕與操作鈕屬既有手稿造型，不列為違規)

#### Scenario: Standard control and tag radii
- **WHEN** buttons, inputs, chips, segmented tracks, `Tag` or `SideTag` are styled
- **THEN** buttons, inputs, chips and segmented tracks SHALL use `--radius-ctl`, and `Tag` and `SideTag` SHALL keep `--radius-sm`

### Requirement: 視覺規則：間距

Block, card and group spacing SHALL use `--space-*`, and no step SHALL be added. The density tokens of `styles.scss`, control trims under 8 px and spacing fixed by a handoff design are exempt. The gap inside a group SHALL be smaller than the gap between groups. Text SHALL NOT sit against a card edge, and no large empty area SHALL be left that does nothing.

#### Scenario: Spacing by level
- **WHEN** a card holds two groups of fields
- **THEN** the gap between the groups SHALL be a `--space-*` step larger than the gap between fields inside a group

#### Scenario: Exempt spacing values
- **WHEN** a component uses a density token from `styles.scss`, a control trim under 8 px or spacing fixed by a handoff design
- **THEN** that spacing SHALL be exempt from the `--space-*` requirement

### Requirement: 視覺規則：對齊與版面

A heading, its body text, icons and buttons SHALL align to one baseline or edge. Icons of one level SHALL share size, stroke weight and distance to their text. Menu levels SHALL be told apart by indentation. Size SHALL follow importance: a page SHALL NOT render all its content as equal cards.

#### Scenario: Heading, icon and layout alignment
- **GIVEN** a settings page with a section heading, three 16 px navigation icons, a nested submenu and a primary summary beside two detail panels
- **WHEN** the page is laid out
- **THEN** the heading, body text, icons and buttons SHALL align to one baseline or edge, the icons SHALL share size, stroke weight and distance to their labels, submenu items SHALL be indented further than their parents, and the primary summary SHALL be sized larger than the detail panels rather than rendered as equal cards

### Requirement: 視覺規則：層級

A block SHALL have one visual focal point. All the text of a block SHALL NOT be bold. Supporting text MAY be lighter but SHALL keep 4.5:1 contrast, counting any `opacity` applied to it. The key figure SHALL be the most prominent thing in its block.

#### Scenario: Faded supporting text
- **WHEN** a caption is dimmed
- **THEN** its colour together with any `opacity` SHALL be at least 4.5:1 on its surface in light and in dark

### Requirement: 視覺規則：顏色與裝飾

A change SHALL NOT add an elevation shadow that is not one of `--app-card-shadow`, `--app-raised-shadow` or `--app-inset-line`, a gradient or a glow added for looks, or a coloured icon background that marks nothing. The value of `--app-primary` SHALL NOT change; adding a token for text on `--app-primary-soft` is allowed. Cards inside cards and repeated borders SHALL be avoided. A state SHALL NOT be told by colour alone: it carries text, a sign or an icon as well.

#### Scenario: Elevation and glow
- **WHEN** a floating control needs lift
- **THEN** it SHALL take `--app-raised-shadow`, and a coloured, blurred shadow around it SHALL NOT be added

#### Scenario: State without colour
- **WHEN** a row is marked overdue
- **THEN** it SHALL show the word 已逾期 or an icon, and the red or berry colour alone SHALL NOT be the only cue

#### Scenario: Text token on primary soft
- **WHEN** dark-theme text sitting on `--app-primary-soft` needs stronger contrast
- **THEN** adding a token for text on `--app-primary-soft` SHALL be allowed while the value of `--app-primary` SHALL remain unchanged

#### Scenario: Focus rings and structural box-shadows
- **WHEN** a control renders a focus ring or a 0-blur outline or side-mark `box-shadow`
- **THEN** it SHALL be outside the decoration rule

#### Scenario: Expanded sidebar active icon fill
- **WHEN** the expanded sidebar uses a fill behind the active navigation icon
- **THEN** it SHALL be outside the decoration rule

#### Scenario: Owner-chosen category and account colours
- **WHEN** a category or account displays an owner-chosen colour
- **THEN** it SHALL be outside the decoration rule

#### Scenario: Functional colour ramps and loading skeletons
- **WHEN** a view renders a functional colour ramp or a loading skeleton
- **THEN** it SHALL be outside the decoration rule

### Requirement: 視覺規則：內容

A screen SHALL show only features that exist. Example and test values SHALL be invented.

#### Scenario: Existing features and invented values
- **GIVEN** a summary screen with a test fixture
- **WHEN** the screen and fixture are authored
- **THEN** the screen SHALL show only implemented features, and the fixture SHALL use invented values such as account `00001234` and amount `1,250`

### Requirement: 交付前視覺驗收

A change to frontend styles, templates or layout SHALL NOT be reported as done until it has been looked at in a running browser. Screenshots SHALL NOT be committed, and SHALL NOT be pasted into a pull request or an issue: the pull request states the pages, the widths and the themes checked and the result. Where no browser can be opened, the report SHALL say the visual check was not done and SHALL NOT call the change checked.

#### Scenario: Invented seed data only
- **WHEN** the frontend is started for the visual check
- **THEN** it SHALL run on invented seed data only, with no connection to a real database

#### Scenario: Pages, widths and themes
- **WHEN** a pull request changes one page
- **THEN** each page touched SHALL be screenshotted and checked at 1440, 820 and 390 px in light and in dark, six views in all

#### Scenario: Checklist and re-check loop
- **WHEN** the screenshots are reviewed
- **THEN** the check SHALL go through radius, spacing, alignment, focal point, decoration, information density, colour and fit across screens, fix what it finds and screenshot again until nothing is left

#### Scenario: A tablet width is wide
- **WHEN** a page is checked at 820 px
- **THEN** the page SHALL be in the wide layout (760 px and above is wide, not the phone layout), with the sidebar as the rail and a detail opening as a sheet

#### Scenario: Nothing from the check is kept
- **WHEN** the check is done
- **THEN** the screenshots SHALL stay outside the repository, and the pull request text SHALL list pages, widths, themes and result only

#### Scenario: No browser available
- **GIVEN** the environment cannot open a browser
- **WHEN** the change is reported
- **THEN** the report SHALL state that the visual check could not be done
