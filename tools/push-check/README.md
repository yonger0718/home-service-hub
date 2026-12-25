# Push check

A check of shapes, run before a push leaves the machine. It backs the rule in `AGENTS.md` and `CLAUDE.md` that this
public repository holds invented data only. It is a second look, not a guarantee: it cannot tell a real amount, date
or name from an invented one, and it does not replace reading your own diff.

It works on shapes alone. It knows no real value, reads no database and keeps no list of values, on the machine or
in the repository.

## What it looks at

Only what a push adds: the added lines and the commit messages of the commits that the remote does not have yet.
Files already in the repository are not scanned.

## What blocks

| Rule | Shape |
|---|---|
| `wire-reference` | a wire reference: a date, eight letters or digits of the sending bank (at least one letter), a six-digit sequence |
| `card-number` | a card number of a known network (by first digits and length) whose check digit is right, plain or in groups |
| `account-number` | eight or more digits right after a word for an account, a card or a routing number, in English or Chinese |

A fourth rule, `unreadable-diff`, blocks when the check cannot read part of the diff (a file header or a hunk it does
not understand). Nothing is skipped silently: what cannot be checked does not go out unchecked. File names that git
writes in quotes (a tab, a quote, a backslash in the name) and names outside ASCII are read, and lines are told apart
by the hunk's line counts, so an added line that itself starts with `++ ` is still a line and not a file header.

## What only warns

Long digit runs (twelve or more), IBAN-like text, e-mail addresses outside the example domains (a `Co-authored-by`
line is left alone), private host names, and a letter with nine digits that passes the check of a national id
number. A warning does not stop the push. Look at each one.

## Invented values

**An invented identifier starts with `0000`.** A card number, an account number, a wire reference or any long
number that starts with four zeros never blocks and never warns. That is the one way to write them; there are no
per-line markers and no allow list.

A published test card number of a real network still blocks, because the check cannot tell it from a real card.
Write the `0000` form instead.

## Enable it

```sh
sh tools/push-check/install.sh            # once per clone
sh tools/push-check/install.sh --status   # is it installed and current?
```

The hook goes into the clone's shared hooks folder, so one run covers the main checkout and every worktree, the
ones made later included. A worktree on a branch older than this folder uses the checker from the remote's `main`.

On another machine: clone, then run the install line once. Hooks are never cloned, so a fresh clone is unchecked
until then. Python 3.8 or newer is the only requirement. If `core.hooksPath` is set, the script says so and stops.

## Check text before it is posted

A pull request body, an issue or a review comment does not pass through a push. Check the text first:

```sh
python3 tools/push-check/push_check.py --text body.md
gh issue view 123 --json body -q .body | python3 tools/push-check/push_check.py --text
python3 tools/push-check/push_check.py --range origin/main..HEAD   # the commits of a branch, before pushing
```

## When it blocks

The output gives the rule, the place and the shape of the value with every letter and digit masked. The value
itself is never printed. Replace the value with an invented one and commit again; if the value sits in an earlier
commit of the push, rewrite that local commit, because the push carries every commit.

`git push --no-verify` skips the hook. That is the owner's call alone, case by case.

## Tests

```sh
python3 -m unittest discover -s tools/push-check -p "test_*.py"
```

The samples in the tests are put together at run time, so the test file itself passes the check.
