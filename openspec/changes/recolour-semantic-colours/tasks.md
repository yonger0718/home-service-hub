## 1. Tokens

- [x] `styles.scss`: four inks and soft fills in both themes, `--app-on-state`, `--app-slate`, toast inks; `--app-banner-warn` pair removed
- [x] Dark amber searched for a value at least 10 (CIEDE2000) from the market red and green under simulated deuteranopia and protanopia; `#fdcc5b` chosen (lowest figure 12.2)

## 2. Usage

- [x] State marks that named the market red / green use the semantic tokens (42 places in 19 files); amounts stay on the market pair: the category picker's chosen row, the entry form's 手續費 chip, the portfolio timeline's income amount
- [x] Status pills that used the amount tone on the warning fill use danger (overdue, expired) or warning (需檢查) on their own fill
- [x] Text on solid danger fills uses `--app-on-state`
- [x] Asset bar segments, 持股配置 series and the calendar 發票 mark use chart / slate colours

## 3. Tests and evidence

- [x] `contrast.spec.ts`: pinned inks and fills, contrast on every surface, colour difference from the market colours (normal, deuteranopia, protanopia), CIEDE2000 reference pairs, usage guards
- [x] Component specs that name the tokens
- [x] Numbers table generated from the final token values; before / after screenshots at 390 and 1440 px in both themes with invented data (kept outside the repository)

## 4. Archive

- [ ] Archive after the release that ships this change
