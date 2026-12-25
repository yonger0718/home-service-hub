## ADDED Requirements

### Requirement: Document language, title and theme colour

`index.html` SHALL declare `lang="zh-Hant"` and the document title `HomeHub`. A `theme-color` meta SHALL equal the `--app-bg` value of the resolved theme, set before first paint by the same script that resolves the theme and updated when the theme changes.

#### Scenario: First paint in dark
- **GIVEN** the stored theme is dark
- **WHEN** the document loads
- **THEN** the `theme-color` meta SHALL be the dark `--app-bg` before Angular starts

#### Scenario: Theme switched in Settings
- **WHEN** the owner switches from dark to light
- **THEN** the `theme-color` meta SHALL change to the light `--app-bg`

### Requirement: Web app manifest matches the deployment

`manifest.json` SHALL take `theme_color` and `background_color` from the light `--app-bg`, and its `start_url` and `scope` SHALL resolve under the app's base href.

#### Scenario: Installed app opens the app
- **GIVEN** the app is served under `/hub/`
- **WHEN** the installed app is launched
- **THEN** it SHALL open `/hub/` and navigation inside `/hub/` SHALL stay in the standalone window
