## MODIFIED Requirements

### Requirement: Navigation badges

A `NavItem` MAY carry a dot (plus an accessible label) when its page has a counted notification task; counts SHALL appear only on the 通知 entry points (`frontend-notification-center`). A dot SHALL be `--c-red-ink` for overdue or failed work and `--app-primary` otherwise. The phone tab bar SHALL show a dot on a non-active group tab that has any dot. A failing source SHALL hide its dot. No dot or count SHALL render while badges are off in Settings.

#### Scenario: Count in the sidebar, dot on the phone tab
- **GIVEN** two dividends are past their payment date and unconfirmed
- **WHEN** the app renders at 1440px
- **THEN** the 股利 item SHALL show a dot labelled `2 筆待確認收款` and 通知 SHALL include the batch in its count
- **AND** at 390px on the 財務 tab the 投資 tab SHALL show a dot

#### Scenario: Failed badge source
- **WHEN** the reminder sources fail to load
- **THEN** 記帳記錄 and 帳戶 SHALL render without a dot and no error SHALL be shown in the navigation

#### Scenario: Import failure dot
- **WHEN** `GET /api/portfolio/imports/recalc/status` reports the latest import chain as failed
- **THEN** the 匯入 item SHALL show a red dot labelled 最近一次匯入失敗

#### Scenario: Pending 國泰 dates dot
- **GIVEN** two 國泰 statement dates need the owner and there is no import failure and no bad 國泰 run
- **THEN** the 匯入 item SHALL show an `--app-primary` dot labelled 2 天的國泰對帳單待處理

#### Scenario: Badges off
- **GIVEN** badges are turned off in Settings
- **WHEN** two dividends are pending
- **THEN** no count or dot SHALL render anywhere

### Requirement: Pane state belongs to two-pane layouts

Only layouts that open and close a right pane SHALL write the shell's pane state. The shell SHALL NOT assume a column ratio.

#### Scenario: Cash account page
- **WHEN** the owner opens `/portfolio/accounts/1` at 1440 px
- **THEN** the sidebar SHALL keep its stored width

#### Scenario: Accounting pane
- **WHEN** an entry is open in the accounting pane at 1440 px
- **THEN** the accounting layout SHALL have written the pane state, and no floating button SHALL render

## ADDED Requirements

### Requirement: 記一筆 shortcut without a floating button

No floating 記一筆 button SHALL render at any width: from 760 px the sidebar's 記一筆 control is the entry point, below 760 px the tab bar's "+". `N` SHALL open the entry form from any route outside text fields. Page headers SHALL NOT contain a 記一筆 button. Pages SHALL NOT reserve bottom space for a floating button.

#### Scenario: No floating button
- **WHEN** `/portfolio` renders at 800 px or 1024 px
- **THEN** no floating button SHALL render and the sidebar 記一筆 link SHALL be present

#### Scenario: N from anywhere
- **WHEN** the owner presses `N` on `/portfolio` or `/accounting/reports` with no text field focused
- **THEN** the entry form SHALL open

#### Scenario: Page create actions stay secondary
- **WHEN** `/portfolio/transactions` renders
- **THEN** its 新增交易 button SHALL use the soft-primary style and no 記一筆 button SHALL appear in the page header

### Requirement: Sidebar 記一筆 entry point

From 760px the sidebar SHALL show a 記一筆 link at the top of its navigation, above the first group, on every page, inert with the sidebar while the 760–1023px sheet is open, and SHALL NOT render below 760px. Expanded it SHALL be a full-width filled `--app-primary` button with a + icon and the text 記一筆; as a rail, a filled + icon button named `記一筆（快捷鍵 N）` with a one-line tooltip. A click SHALL open the entry form, asking first when a form is dirty; on the new-entry form a plain click does nothing.

#### Scenario: Expanded sidebar
- **WHEN** the owner opens `/portfolio` at 1440px
- **THEN** the first element of the sidebar navigation SHALL be a link with the text 記一筆 whose href is `/accounting/entry`

#### Scenario: Rail sidebar
- **WHEN** the sidebar is a rail
- **THEN** the control SHALL show only a + icon, be named `記一筆（快捷鍵 N）` and show the tooltip on hover or focus

#### Scenario: Report pages keep it
- **WHEN** the owner opens `/accounting/reports` at 1440px
- **THEN** the sidebar 記一筆 link SHALL be present

#### Scenario: Dirty form, calendar day and modified clicks
- **GIVEN** the owner is on the calendar at `?month=2026-10&day=2026-10-21` with an unsaved entry form
- **WHEN** the owner clicks the sidebar control and confirms 放棄
- **THEN** the entry form SHALL open with that month and day, and a ctrl- or meta-click SHALL be left to the browser

#### Scenario: New-entry form
- **GIVEN** the owner is on `/accounting/entry` with unsaved input
- **WHEN** the owner clicks the sidebar control
- **THEN** no discard prompt SHALL appear and no navigation SHALL happen; on an entry's edit form the click SHALL still ask first

#### Scenario: Phone
- **WHEN** the viewport is narrower than 760px
- **THEN** the sidebar control SHALL NOT render

## REMOVED Requirements

### Requirement: App-wide 記一筆 floating button

**Reason**: The sidebar's 記一筆 control (expanded and rail), the `N` shortcut and the phone tab bar's "+" already open the entry form everywhere; the floating button duplicated them and covered content (report tables, the review flow, the toast, the accounting panes).

**Migration**: Use the sidebar 記一筆 control or `N` from 760 px and the tab bar's "+" below 760 px. The `N` shortcut and the rule that page headers carry no 記一筆 button move to "記一筆 shortcut without a floating button".

### Requirement: Sidebar 記一筆 control

**Reason**: It defined the control's behaviour by reference to the floating button, which is gone.

**Migration**: The same control, with its behaviour stated directly, is "Sidebar 記一筆 entry point".
