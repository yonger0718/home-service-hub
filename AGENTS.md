# AGENTS.md

Instructions for coding and review agents working in this repository. The project overview, layout, commands and
conventions are in [CLAUDE.md](CLAUDE.md); they apply to every agent. The rule below is repeated here because it
applies before anything else.

## Public repository: invented data only

This repository is public. Nothing that describes a real person's money may enter it, in any form.

Never put any of these in code, tests, fixtures, sample files, documents, OpenSpec changes, commit messages, branch
names, pull request titles and descriptions, review comments or issues:

- a real trade, deposit, withdrawal, dividend, card purchase or statement line: its date together with its amount,
  quantity or price;
- a real balance, statement total, holding or position size;
- a real account number, card number or any part of one (last digits included), customer or member number;
- a real reference: wire or transfer reference, order id, authorisation code, confirmation number, invoice number;
- a real name, address, e-mail address, phone number, or a credential of any kind.

How to work with that:

- Invent every value in a test or an example. Keep the shape (column layout, date format, number of decimals, kind
  of row) and change the content. Do not shift, round or scale a real value; make a new one.
- Never copy from a production database, a copy of one, a dry-run output, a log, a statement or a broker export.
  A number that came out of a run against real data is real data.
- Reports, listings and before/after comparisons made from real data stay on the host, outside the repository.
  In a pull request or an issue, say what kind of thing was checked and how many, not which and how much.
- A market fact is not private: ticker symbols, public prices and exchange rates, market holidays.
- When a change replaces a value that should not have been there, describe the change neutrally and do not say
  which values were real.
- If you find such a value in the repository, do not quote it anywhere. Tell the owner the file and the kind of
  value, outside the repository.
- Write an invented identifier (account number, card number, wire reference, any long number) so that it starts
  with `0000`. The push check lets that form through and stops the shapes of real ones.
- Enable the push check once per clone: `sh tools/push-check/install.sh` (it covers every worktree). Before you
  open a pull request or an issue, or post a comment, run the text through
  `python3 tools/push-check/push_check.py --text <file>`. Details: `tools/push-check/README.md`.
- The check looks at shapes only. A push that passes can still carry a real amount, date or name; the rules above
  stay yours to keep.

## Calendar days

- Calendar days are Taipei days (Asia/Taipei); never take one from the host clock, `date.today()` or `toISOString()`.
- Open database engines only through `shared_lib.database` (`create_db_engine` / `create_taipei_engine`): every
  PostgreSQL session then runs in Asia/Taipei whatever the server's setting. Never call `create_engine` directly in
  service code.

## Branches

- After a pull request is merged, delete its branch: the remote branch and the local one. Check first that the
  remote branch still points at the merged head; if it moved, leave it and tell the owner.
- Never delete `main` or a `contrib/*` branch.
