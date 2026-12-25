#!/usr/bin/env python3
"""Format check for text that is about to leave this machine.

It looks at shapes only. It does not know any real value, reads no database and keeps no list of values.

Three shapes block (high confidence):
  wire-reference   a wire reference: a date, eight letters or digits of the sending bank, a six-digit sequence
  card-number      a card number of a known network whose check digit is right
  account-number   eight or more digits written right after a word for an account, a card or a routing number

A diff the check cannot read also blocks (unreadable-diff): nothing is skipped silently.

Everything else only warns: long digit runs, IBAN-like text, e-mail addresses (not on a co-author line), private
host names, and a letter with nine digits that passes the check of a national id number.

An invented identifier starts with 0000. Such a value never blocks and never warns.

Modes:
  push_check.py --pre-push <remote>     called by the pre-push hook; reads the ref lines git writes to stdin and
                                        checks the added lines and the messages of the commits being pushed
  push_check.py --range <rev-range>     the same check for any commit range, for example origin/main..HEAD
  push_check.py --text [FILE ...]       check plain text (a pull request or issue body); no FILE or - reads stdin

Exit status: 1 when a blocking shape was found, otherwise 0. A finding is printed as its place and its shape with
every letter and digit masked; the value itself is never printed.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

RESERVED = "0000"  # an invented identifier starts with this
ZERO = "0" * 40

WIRE = re.compile(
    r"(?<![A-Za-z0-9])(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?P<bank>[A-Z0-9]{8})\d{6}(?![A-Za-z0-9])"
)
CARD_PLAIN = re.compile(r"(?<![A-Za-z0-9.])\d{15,19}(?![A-Za-z0-9]|\.\d)")
CARD_GROUPED = re.compile(
    r"(?<![A-Za-z0-9.])(?:\d{4}(?P<a>[ -])\d{4}(?P=a)\d{4}(?P=a)\d{4}|\d{4}(?P<b>[ -])\d{6}(?P=b)\d{5})(?![A-Za-z0-9]|\.\d)"
)
ACCOUNT_WORD = (
    r"(?:account|acct|a/c|iban|routing|aba|card|帳號|帳戶號碼|帳戶|戶號|卡號)"
    r"(?:[ _]?(?:no\.?|num(?:ber)?|#))?"
)
ACCOUNT = re.compile(
    r"(?i)(?<![A-Za-z])" + ACCOUNT_WORD + r"[\s:=：#\"'「（(]{0,6}(?P<value>\d(?:[ -]?\d){7,23})(?![A-Za-z0-9])"
)
LONG_DIGITS = re.compile(r"(?<![A-Za-z0-9.])\d{12,}(?![A-Za-z0-9]|\.\d)")
IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?![A-Za-z0-9])")
EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
PRIVATE_HOST = re.compile(r"(?i)(?<![A-Za-z0-9-])[a-z0-9-]+\.[a-z0-9-]+\.ts\.net(?![A-Za-z0-9-])")
NATIONAL_ID = re.compile(r"(?<![A-Za-z0-9])[A-Z][12]\d{8}(?![A-Za-z0-9])")
SAFE_MAIL_DOMAINS = ("example.com", "example.org", "example.net", "users.noreply.github.com", "anthropic.com")
ID_LETTERS = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))
ID_SAMPLE = "A" + "123456789"  # the placeholder every form and textbook prints


def digits_of(text):
    return re.sub(r"\D", "", text)


def luhn_ok(number):
    total = 0
    for index, char in enumerate(reversed(number)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def national_id_ok(text):
    """True when a letter-and-nine-digits text passes the check of a Taiwan id number (and is not the placeholder)."""
    if text == ID_SAMPLE:
        return False
    code = ID_LETTERS[text[0]]
    total = code // 10 + 9 * (code % 10) + int(text[9])
    total += sum(int(digit) * weight for digit, weight in zip(text[1:9], range(8, 0, -1)))
    return total % 10 == 0


def card_network(number):
    """The network a number belongs to by its first digits and length, or None."""
    length = len(number)
    two, four = int(number[:2]), int(number[:4])
    if number[0] == "4" and length == 16:
        return "visa"
    if (51 <= two <= 55 or 2221 <= four <= 2720) and length == 16:
        return "mastercard"
    if two in (34, 37) and length == 15:
        return "amex"
    if 3528 <= four <= 3589 and length == 16:
        return "jcb"
    if (four == 6011 or two == 65) and length == 16:
        return "discover"
    if two == 62 and 16 <= length <= 19:
        return "unionpay"
    return None


def mask(text):
    """The shape of a value: letters become A or a, digits become 9. The value itself is never shown."""
    text = re.sub(r"[A-Z]", "A", text)
    text = re.sub(r"[a-z]", "a", text)
    return re.sub(r"\d", "9", text)


def findings_in(line):
    """Yield (level, rule, shape) for one line of text. level is 'block' or 'warn'."""
    taken = []  # spans already reported as blocking, so a warning does not repeat them

    def free(span):
        return all(span[1] <= start or span[0] >= end for start, end in taken)

    for match in WIRE.finditer(line):
        if re.search(r"[A-Z]", match.group("bank")):
            taken.append(match.span())
            yield "block", "wire-reference", mask(match.group(0))
    for pattern in (CARD_GROUPED, CARD_PLAIN):
        for match in pattern.finditer(line):
            number = digits_of(match.group(0))
            if number.startswith(RESERVED) or not free(match.span()):
                continue
            if card_network(number) and luhn_ok(number):
                taken.append(match.span())
                yield "block", "card-number", mask(match.group(0))
    for match in ACCOUNT.finditer(line):
        span = match.span("value")
        number = digits_of(match.group("value"))
        if number.startswith(RESERVED) or not free(span):
            continue
        taken.append(span)
        yield "block", "account-number", mask(match.group(0))
    for match in LONG_DIGITS.finditer(line):
        if free(match.span()) and not match.group(0).startswith(RESERVED):
            yield "warn", "long-digit-run", mask(match.group(0))
    for match in IBAN.finditer(line):
        if free(match.span()) and RESERVED not in match.group(0)[:8]:
            yield "warn", "iban-like", mask(match.group(0))
    trailer = line.lower().startswith("co-authored-by:")  # a co-author line names a public author on purpose
    for match in EMAIL.finditer(line):
        if trailer:
            break
        domain = match.group("domain").lower()
        if not any(domain == safe or domain.endswith("." + safe) for safe in SAFE_MAIL_DOMAINS):
            yield "warn", "e-mail-address", mask(match.group(0))
    for match in PRIVATE_HOST.finditer(line):
        yield "warn", "private-host-name", mask(match.group(0))
    for match in NATIONAL_ID.finditer(line):
        if free(match.span()) and national_id_ok(match.group(0)):
            yield "warn", "national-id-shape", mask(match.group(0))


def check_lines(where, numbered_lines, report):
    for number, line in numbered_lines:
        for level, rule, shape in findings_in(line):
            report.append((level, rule, "%s:%s" % (where, number), shape))


def git(*args):
    done = subprocess.run(("git",) + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()[:200]))
    return done.stdout.decode("utf-8", "replace")


HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
UNREADABLE = "(unreadable path)"
ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def unquote(text):
    """Undo the quoting git puts around a path with a tab, a quote, a backslash or a control character in it.
    Returns None when the text is not a well-formed quoted path."""
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return None
    body, out, index = text[1:-1], bytearray(), 0
    while index < len(body):
        char = body[index]
        if char == '"':
            return None
        if char != "\\":
            out += char.encode("utf-8")
            index += 1
            continue
        escape = body[index + 1:index + 2]
        if escape in ESCAPES:
            out.append(ESCAPES[escape])
            index += 2
        elif re.match(r"[0-3][0-7]{2}", body[index + 1:index + 4]):
            out.append(int(body[index + 1:index + 4], 8))
            index += 4
        else:
            return None
    return out.decode("utf-8", "replace")


def header_path(line):
    """The path of a `+++ ` file header: a string, None for a deleted file, or UNREADABLE."""
    rest = line[4:]
    if rest.endswith("\t"):  # git ends a name that holds a space with a tab, quoted or not; a tab inside a name is always escaped
        rest = rest[:-1]
    if rest == "/dev/null":
        return None
    if rest.startswith('"'):
        path = unquote(rest)
        return path[2:] if path is not None and path.startswith("b/") and len(path) > 2 else UNREADABLE
    return rest[2:] if rest.startswith("b/") and len(rest) > 2 else UNREADABLE


def parse_diff(diff):
    """Walk a unified diff made with no context lines. Yield ("line", path, line number, text) for every added
    line and ("unreadable", text) for anything that cannot be attributed to a file.

    Lines are told apart by the hunk header's counts, never by how they look: an added line whose own text starts
    with "++ " reads "+++ ..." in the diff and must not be taken for a file header."""
    path, number, old_left, new_left = None, 0, 0, 0
    for raw in diff.split("\n"):
        if old_left or new_left:
            mark = raw[:1]
            if mark == "+" and new_left:
                new_left -= 1
                if path is None:
                    yield "unreadable", raw
                else:
                    yield "line", path, number, raw[1:]
                number += 1
            elif mark == "-" and old_left:
                old_left -= 1
            elif mark == "\\":  # "\ No newline at end of file"
                continue
            else:
                yield "unreadable", raw
                old_left = new_left = 0
            continue
        if raw.startswith("\\"):
            continue
        if raw.startswith("diff --git "):
            path = None
        elif raw.startswith("+++ "):
            path = header_path(raw)
            if path == UNREADABLE:
                yield "unreadable", raw
        elif raw.startswith("@@"):
            hunk = HUNK.match(raw)
            if hunk is None:
                yield "unreadable", raw
                continue
            old_left = int(hunk.group(1)) if hunk.group(1) is not None else 1
            number = int(hunk.group(2))
            new_left = int(hunk.group(3)) if hunk.group(3) is not None else 1


def diff_of(commit):
    """What a commit adds against its first parent, in a form that does not depend on the user's git settings."""
    return git(
        "-c", "core.quotepath=false", "show", "--format=", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv",
        "--src-prefix=a/", "--dst-prefix=b/", "-m", "--first-parent", commit,
    )


def check_diff(where, diff, report):
    for item in parse_diff(diff):
        if item[0] == "unreadable":
            report.append(("block", "unreadable-diff", where, mask(item[1])[:80]))
        else:
            _, path, number, text = item
            check_lines("%s %s" % (where, path), [(number, text)], report)


def check_commits(commits, report):
    for commit in commits:
        short = commit[:8]
        message = git("log", "-1", "--format=%B", commit)
        check_lines("%s message" % short, enumerate(message.split("\n"), 1), report)
        check_diff(short, diff_of(commit), report)


def commits_being_pushed(remote, ref_lines):
    """The commits a push adds to the remote: reachable from what is pushed, not from anything the remote has."""
    commits, seen = [], set()
    for line in ref_lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_sha, remote_sha = parts[1], parts[3]
        if local_sha == ZERO:  # a deletion pushes nothing
            continue
        args = ["rev-list", "--reverse", local_sha]
        if remote_sha != ZERO and subprocess.run(
            ("git", "cat-file", "-e", remote_sha + "^{commit}"), stderr=subprocess.DEVNULL
        ).returncode == 0:
            args.append("^" + remote_sha)
        args += ["--not", "--remotes=" + remote]
        for commit in git(*args).split():
            if commit not in seen:
                seen.add(commit)
                commits.append(commit)
    return commits


def print_report(report, what):
    blocks = [item for item in report if item[0] == "block"]
    warns = [item for item in report if item[0] == "warn"]
    out = sys.stderr
    for level, rule, where, shape in blocks + warns:
        out.write("%s  %-18s %s  shape %s\n" % ("BLOCK" if level == "block" else "warn ", rule, where, shape))
    if any(item[1] == "unreadable-diff" for item in blocks):
        out.write(
            "push check: part of the diff could not be read (unreadable-diff), so those lines were not checked.\n"
            "The push is stopped rather than let through unchecked. Report the shape shown above.\n"
        )
    if blocks:
        out.write(
            "push check: %d blocking shape(s) in %s. Replace them with invented values (an invented identifier\n"
            "starts with %s) and commit again. See tools/push-check/README.md.\n" % (len(blocks), what, RESERVED)
        )
    elif warns:
        out.write("push check: %d warning(s) in %s, nothing blocking. Look at each one before it leaves.\n" % (len(warns), what))
    return 1 if blocks else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Format check for text that is about to leave this machine.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pre-push", metavar="REMOTE", help="hook mode: read the pushed refs from stdin")
    mode.add_argument("--range", metavar="REV_RANGE", help="check the commits of a range, e.g. origin/main..HEAD")
    mode.add_argument("--text", nargs="*", metavar="FILE", help="check plain text files; none or - reads stdin")
    args = parser.parse_args(argv)
    report = []
    if args.pre_push is not None:
        commits = commits_being_pushed(args.pre_push, sys.stdin.read().split("\n"))
        check_commits(commits, report)
        return print_report(report, "%d commit(s) being pushed" % len(commits))
    if args.range is not None:
        commits = git("rev-list", "--reverse", args.range).split()
        check_commits(commits, report)
        return print_report(report, "%d commit(s)" % len(commits))
    files = args.text or ["-"]
    for name in files:
        if name == "-":
            text = sys.stdin.read()
        else:
            with open(name, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        check_lines("stdin" if name == "-" else name, enumerate(text.split("\n"), 1), report)
    return print_report(report, "the text")


if __name__ == "__main__":
    sys.exit(main())
