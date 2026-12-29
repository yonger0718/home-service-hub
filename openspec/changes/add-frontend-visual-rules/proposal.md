## Why

The frontend has tokens (`--space-*`, `--radius-*`, `--fs-*`, elevation) and scanning specs for type size, radius, contrast, emoji and motion. It has no written rule for the judgements a scan cannot make: whether an inner radius suits its outer one, whether a block has one focal point, whether a status relies on colour alone, whether a card earns its size. Nor does it say what must be looked at in a real browser before a visual change counts as done. Pages drift in those places, and a code read alone does not catch it.

## What Changes

- `frontend-design-system` gains two requirements: 「視覺判斷規則」 (radius and shape, spacing, alignment and layout, hierarchy, colour and decoration, content) and 「交付前視覺驗收」 (invented seed data, screenshots at 1440 / 820 / 390 px in both themes, a fixed checklist, nothing kept in the repository). Both point at the existing requirements and specs that already cover a rule instead of restating it.
- `CLAUDE.md` gains a short 「前端視覺規則」 section: a summary that points at the spec.
- An audit of `frontend/src/app` and `frontend/src/styles.scss` against the rules, listing file, line, rule and intended fix. The list is kept outside the repository and goes to the owner first. This change does not edit any frontend code.

Fixes follow as separate pull requests per page or component after the dividends page PR 3, following the owner rulings of 2026-12-29 recorded in `design.md` D5 (A1 – A3, B4 – B6, C1 and the batch order), each with the visual check above.

## Non-goals

- Adding a `--space-*` or `--radius-*` step.
- Changing `--app-primary` or reopening `recolour-semantic-colours` or the 2026-12-25 rulings (`polish-frontend-foundations` D2 – D5) beyond A1 – A3 and C1 in `design.md` D5.
- Changing handoff-fixed items ruled keep: B1 – B3, `logo-lockup`, `sub-nav` chips, `stepper` radius, `statement-detail` blank circle, `item-list` form and legacy breakpoints.
- Growing any token conformance allowlist (they may only shrink, in later fix PRs).
- Any frontend code change in this docs change.

## Impact

- **Specs**: `frontend-design-system` (two requirements added).
- **Docs**: `CLAUDE.md`.
- **Frontend / API / Data / Migration**: none.
