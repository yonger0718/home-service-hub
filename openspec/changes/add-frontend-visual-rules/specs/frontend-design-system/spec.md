## ADDED Requirements

### Requirement: 視覺判斷規則

Frontend styles and templates SHALL follow the visual rules below. A rule that an existing requirement or scanning spec already holds is not repeated here: type sizes and radii as tokens (`Token conformance for type size and radius`), tabular digits and one formatter for money and percent (`Typography stack and tokens`, `Uniform amount formatting`, `Uniform percent formatting`), gain / loss colours (`Gain and loss colours only for gains and losses`), semantic colours and their contrast (`Semantic colour tokens`, `Semantic colours are legible`), line icons (`Line icons for interface chrome`), motion (`Reduced motion floor`), the phone boundary (`One phone boundary`) and invented data in the repository (`CLAUDE.md`, Public repository). Where a rule here disagrees with an existing spec or an owner ruling, the spec or the ruling wins.

**圓角與形狀.** A radius SHALL come from a `--radius-*` token. A nested surface whose outer radius has a `--radius-*` step SHALL take the step nearest to the outer radius less the gap between them. `--radius-pill` is for pill-shaped badges and tags, switch and progress tracks and icon-only round buttons; buttons, inputs, chips and segmented tracks take `--radius-ctl`, `Tag` and `SideTag` keep `--radius-sm`. 膠囊形篩選鈕與操作鈕屬既有手稿造型，不列為違規。 `sub-nav` chips and `stepper` keep their handoff radii. Components of one kind SHALL share one radius.

**間距.** Block, card and group spacing SHALL use `--space-*`, and no step SHALL be added. The density tokens of `styles.scss`, control trims under 8 px and spacing fixed by a handoff design are exempt. The gap inside a group SHALL be smaller than the gap between groups. Text SHALL NOT sit against a card edge, and no large empty area SHALL be left that does nothing.

**對齊與版面.** A heading, its body text, icons and buttons SHALL align to one baseline or edge. Icons of one level SHALL share size, stroke weight and distance to their text. Menu levels SHALL be told apart by indentation. Size SHALL follow importance: a page SHALL NOT render all its content as equal cards.

**層級.** A block SHALL have one visual focal point. All the text of a block SHALL NOT be bold. Supporting text MAY be lighter but SHALL keep 4.5:1 contrast, counting any `opacity` applied to it. The key figure SHALL be the most prominent thing in its block.

**顏色與裝飾.** A change SHALL NOT add a gradient or a glow, change the primary colour tokens, or put a coloured background behind every icon. Elevation SHALL use `--app-card-shadow`, `--app-raised-shadow` and `--app-inset-line`. Cards inside cards and repeated borders SHALL be avoided. A state SHALL NOT be told by colour alone: it carries text, a sign or an icon as well. Outside the rule: the focus ring and 0-blur outline or side-mark `box-shadow`, the expanded sidebar's active icon fill, owner-chosen category and account colours, functional colour ramps and loading skeletons.

**內容.** A screen SHALL show only features that exist. Example and test values SHALL be invented.

#### Scenario: Nested radius
- **GIVEN** a 20 px card (`--radius-xl`) holding a panel inset by 4 px
- **WHEN** the panel's radius is chosen
- **THEN** it SHALL be `--radius-lg` (16 px, the step nearest to 20 − 4), and not a literal

#### Scenario: Pill and control radius
- **WHEN** a text button, an input and a count badge are styled
- **THEN** the button and the input SHALL use `--radius-ctl` and the badge MAY use `--radius-pill`

#### Scenario: Spacing by level
- **WHEN** a card holds two groups of fields
- **THEN** the gap between the groups SHALL be a `--space-*` step larger than the gap between fields inside a group

#### Scenario: Elevation and glow
- **WHEN** a floating control needs lift
- **THEN** it SHALL take `--app-raised-shadow`, and a coloured, blurred shadow around it SHALL NOT be added

#### Scenario: State without colour
- **WHEN** a row is marked overdue
- **THEN** it SHALL show the word 已逾期 or an icon, and the red or berry colour alone SHALL NOT be the only cue

#### Scenario: Faded supporting text
- **WHEN** a caption is dimmed
- **THEN** its colour together with any `opacity` SHALL be at least 4.5:1 on its surface in light and in dark

### Requirement: 交付前視覺驗收

A change to frontend styles, templates or layout SHALL NOT be reported as done until it has been looked at in a running browser. The check SHALL: (1) run the frontend on invented seed data only, with no connection to a real database; (2) screenshot each page touched at 1440, 820 and 390 px; (3) do so in the light and in the dark theme; (4) go through radius, spacing, alignment, focal point, decoration, information density, colour and fit across screens; (5) fix what it finds and screenshot again until nothing is left. At 820 px the page SHALL be in the wide layout (760 px and above is wide), not the phone layout. Screenshots SHALL NOT be committed, and SHALL NOT be pasted into a pull request or an issue: the pull request states the pages, the widths and the themes checked and the result. Where no browser can be opened, the report SHALL say the visual check was not done and SHALL NOT call the change checked.

#### Scenario: A tablet width is wide
- **WHEN** a page is checked at 820 px
- **THEN** the sidebar SHALL be the rail and a detail SHALL open as a sheet, as in the wide layout

#### Scenario: Pages, widths and themes
- **WHEN** a pull request changes one page
- **THEN** it SHALL have been checked at 1440, 820 and 390 px in light and in dark, six views in all

#### Scenario: Nothing from the check is kept
- **WHEN** the check is done
- **THEN** the screenshots SHALL stay outside the repository, and the pull request text SHALL list pages, widths, themes and result only

#### Scenario: No browser available
- **GIVEN** the environment cannot open a browser
- **WHEN** the change is reported
- **THEN** the report SHALL state that the visual check could not be done
