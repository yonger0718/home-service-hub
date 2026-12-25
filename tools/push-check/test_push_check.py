"""Tests for tools/push-check/push_check.py.

Every sample value is put together at run time from harmless pieces, so this file holds no text that the check
itself would stop, and no value here is or was a real one.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import push_check  # noqa: E402


def with_check_digit(body):
    """Append the digit that makes the number pass the card check."""
    for digit in "0123456789":
        if push_check.luhn_ok(body + digit):
            return body + digit
    raise AssertionError("no check digit")


def without_check_digit(body):
    good = with_check_digit(body)
    return good[:-1] + str((int(good[-1]) + 1) % 10)


WIRE = "".join(["2026", "01", "02", "AB", "CD", "EF", "GH", "123", "456"])
VISA = with_check_digit("4" + "1" * 14)
AMEX = with_check_digit("37" + "2" * 12)
MASTER = with_check_digit("53" + "3" * 13)
def national_id(body):
    """Append the digit that makes a letter-and-eight-digits text pass the national id check."""
    for digit in "0123456789":
        if push_check.national_id_ok(body + digit):
            return body + digit
    raise AssertionError("no check digit")


EIGHT = "".join(["12", "34", "56", "78"])
TWELVE = "".join(["98", "76", "54", "32", "10", "12"])


def rules(line):
    return [(level, rule) for level, rule, _ in push_check.findings_in(line)]


class Blocking(unittest.TestCase):
    def test_wire_reference(self):
        self.assertEqual(rules("Wire Funds Received RefNum " + WIRE + " done"), [("block", "wire-reference")])

    def test_wire_reference_needs_a_real_date_and_a_letter(self):
        self.assertNotIn(("block", "wire-reference"), rules("ref " + "2026" + "13" + "02" + "ABCDEFGH" + "123456"))
        self.assertNotIn(("block", "wire-reference"), rules("ref " + "20260102" + "1234" + "5678" + "123456"))

    def test_wire_reference_inside_a_longer_token_is_left_alone(self):
        self.assertEqual(rules("x" + WIRE + "y"), [])

    def test_card_numbers_of_known_networks(self):
        for number in (VISA, AMEX, MASTER):
            self.assertEqual(rules("paid with " + number), [("block", "card-number")], number[:2])

    def test_card_number_written_in_groups(self):
        grouped = " ".join(VISA[i:i + 4] for i in range(0, 16, 4))
        self.assertEqual(rules("card: " + grouped), [("block", "card-number")])
        dashed = "-".join((AMEX[:4], AMEX[4:10], AMEX[10:]))
        self.assertEqual(rules(dashed), [("block", "card-number")])

    def test_card_number_with_a_wrong_check_digit_only_warns(self):
        self.assertEqual(rules("n " + without_check_digit("4" + "1" * 14)), [("warn", "long-digit-run")])

    def test_unknown_network_only_warns(self):
        self.assertEqual(rules("n " + with_check_digit("9" + "1" * 14)), [("warn", "long-digit-run")])

    def test_account_number_after_a_keyword(self):
        for text in ("account number: " + EIGHT, "acct# " + EIGHT, "Account No. " + EIGHT, "routing " + EIGHT + "9",
                     "帳號：" + EIGHT, "卡號 " + EIGHT, "account_number=" + EIGHT, "IBAN " + EIGHT + EIGHT):
            self.assertEqual(rules(text), [("block", "account-number")], text[:12])

    def test_account_number_with_separators(self):
        self.assertEqual(rules("帳號 " + "-".join((EIGHT[:3], EIGHT[3:6], EIGHT[6:] + "90"))), [("block", "account-number")])

    def test_short_or_unlabelled_numbers_do_not_block(self):
        self.assertEqual(rules("account 74 and account_id=" + EIGHT), [])
        self.assertEqual(rules("accounts " + EIGHT), [])
        self.assertEqual(rules("total " + EIGHT), [])


class Invented(unittest.TestCase):
    def test_reserved_prefix_passes_everything(self):
        self.assertEqual(rules("account number: 0000" + EIGHT), [])
        self.assertEqual(rules("card 0000" + "1" * 12), [])
        self.assertEqual(rules("RefNum 0000" + "0102" + "ABCDEFGH" + "123456"), [])
        self.assertEqual(rules("id 0000" + TWELVE), [])


class Warnings(unittest.TestCase):
    def test_long_digit_run(self):
        self.assertEqual(rules("id " + TWELVE), [("warn", "long-digit-run")])
        self.assertEqual(rules("amount " + TWELVE + ".25"), [])

    def test_mail_addresses(self):
        self.assertEqual(rules("write to someone" + "@" + "mail.invalid"), [("warn", "e-mail-address")])
        self.assertEqual(rules("write to someone" + "@" + "example.com"), [])
        self.assertEqual(rules("Co-Authored-By: X <noreply" + "@" + "anthropic.com>"), [])
        self.assertEqual(rules("Co-authored-by: some-agent <bot" + "@" + "mail.invalid>"), [])

    def test_private_host_and_national_id_and_iban(self):
        self.assertEqual(rules("https://box" + ".some-net" + ".ts.net/hub/"), [("warn", "private-host-name")])
        good = national_id("B1" + "2345" + "678")
        self.assertEqual(rules("id " + good), [("warn", "national-id-shape")])
        self.assertEqual(rules("id " + good[:-1] + str((int(good[-1]) + 1) % 10)), [])
        self.assertEqual(rules("id A" + "123456789"), [])
        self.assertEqual(rules("to GB" + "12" + "ABCD" + EIGHT + "12"), [("warn", "iban-like")])

    def test_ordinary_text_is_quiet(self):
        for text in ("2026-12-25 10:35:00 UTC", "commit 14dc389498291641f517f418bb464e0db8144e21", "NT$1,234,567.00",
                     "sha256:" + "ab12" * 16, "port 18081 and 127.0.0.1:8000", "v1.49.1-noble", "#559 and PR 558"):
            self.assertEqual(rules(text), [], text)


class Masking(unittest.TestCase):
    def test_the_value_is_never_printed(self):
        report = []
        push_check.check_lines("x", [(1, "RefNum " + WIRE), (2, "card " + VISA)], report)
        err = io.StringIO()
        with redirect_stderr(err):
            status = push_check.print_report(report, "the text")
        self.assertEqual(status, 1)
        self.assertNotIn(WIRE, err.getvalue())
        self.assertNotIn(VISA, err.getvalue())
        self.assertIn("99999999AAAAAAAA999999", err.getvalue())


def run(cwd, *args, **kwargs):
    return subprocess.run(args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, **kwargs)


class PushHook(unittest.TestCase):
    """A real push between two throwaway repositories, with the hook installed by install.sh."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.remote, self.work = base / "remote.git", base / "work"
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        self.env = env
        run(base, "git", "init", "-q", "--bare", str(self.remote), env=env)
        run(base, "git", "init", "-q", str(self.work), env=env)
        for key, value in (("user.name", "Test"), ("user.email", "test" + "@" + "example.com")):
            run(self.work, "git", "config", key, value, env=env)
        run(self.work, "git", "remote", "add", "origin", str(self.remote), env=env)
        tools = self.work / "tools" / "push-check"
        tools.mkdir(parents=True)
        for name in ("push_check.py", "pre-push", "install.sh"):
            (tools / name).write_text((HERE / name).read_text(encoding="utf-8"), encoding="utf-8")
        self.commit("old.txt", "an old line: account number " + EIGHT + "\n", "first")
        self.assertEqual(run(self.work, "git", "push", "-q", "origin", "HEAD:refs/heads/main", env=env).returncode, 0)
        run(self.work, "git", "fetch", "-q", "origin", env=env)
        done = run(self.work, "sh", "tools/push-check/install.sh", env=env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, name, text, message):
        (self.work / name).write_text(text, encoding="utf-8")
        run(self.work, "git", "add", "-A", env=self.env)
        done = run(self.work, "git", "commit", "-q", "-m", message, env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def push(self, cwd=None, ref="HEAD:refs/heads/topic"):
        return run(cwd or self.work, "git", "push", "origin", ref, env=self.env)

    def test_clean_push_passes_and_existing_lines_are_not_scanned(self):
        self.commit("new.txt", "nothing special\n", "second")
        done = self.push()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("BLOCK", done.stderr)

    def test_added_line_blocks_the_push(self):
        self.commit("new.txt", "RefNum " + WIRE + "\n", "second")
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("wire-reference", done.stderr)
        self.assertIn("new.txt:1", done.stderr)
        self.assertNotIn(WIRE, done.stderr)

    def test_commit_message_blocks_the_push(self):
        self.commit("new.txt", "fine\n", "paid with " + VISA)
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("message", done.stderr)

    def test_warning_does_not_block(self):
        self.commit("new.txt", "id " + TWELVE + "\n", "second")
        done = self.push()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("long-digit-run", done.stderr)

    def test_removed_and_fixed_lines(self):
        self.commit("new.txt", "card " + VISA + "\n", "second")
        self.assertNotEqual(self.push().returncode, 0)
        self.commit("new.txt", "card 0000" + "1" * 12 + "\n", "third")
        # the earlier commit still carries the value, so the push stays blocked until history is rewritten locally
        self.assertNotEqual(self.push().returncode, 0)

    def test_hook_works_in_another_worktree_and_on_a_branch_without_the_checker(self):
        other = Path(self.tmp.name) / "other"
        done = run(self.work, "git", "worktree", "add", "-q", "-b", "side", str(other), "origin/main", env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        (other / "side.txt").write_text("acct# " + EIGHT + "\n", encoding="utf-8")
        run(other, "git", "add", "-A", env=self.env)
        run(other, "git", "commit", "-q", "-m", "side", env=self.env)
        done = self.push(cwd=other, ref="HEAD:refs/heads/side")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("account-number", done.stderr)
        # a branch that removed the tools folder still gets the checker from origin/main
        run(other, "git", "rm", "-q", "-r", "tools", env=self.env)
        run(other, "git", "commit", "-q", "-m", "no tools", env=self.env)
        done = self.push(cwd=other, ref="HEAD:refs/heads/side")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("account-number", done.stderr)

    def test_install_status_and_foreign_hook(self):
        done = run(self.work, "sh", "tools/push-check/install.sh", "--status", env=self.env)
        self.assertEqual(done.returncode, 0, done.stdout)
        hook = self.work / ".git" / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        done = run(self.work, "sh", "tools/push-check/install.sh", env=self.env)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")


class DiffParsing(unittest.TestCase):
    """The diff walker: lines are told apart by hunk counts, quoted paths are read, nothing is skipped silently."""

    def lines(self, diff):
        return [item for item in push_check.parse_diff(diff)]

    def test_added_line_that_looks_like_a_file_header(self):
        diff = "\n".join([
            "diff --git a/notes.md b/notes.md", "--- a/notes.md", "+++ b/notes.md", "@@ -3,2 +3,3 @@",
            "--- an old line that looks like a header", "-plain old line",
            "+++ a new line that starts with two plus signs", "+second new line", "+third new line", ""])
        self.assertEqual(self.lines(diff), [
            ("line", "notes.md", 3, "++ a new line that starts with two plus signs"),
            ("line", "notes.md", 4, "second new line"), ("line", "notes.md", 5, "third new line")])

    def test_two_files_and_default_counts(self):
        diff = "\n".join([
            "diff --git a/one.txt b/one.txt", "--- a/one.txt", "+++ b/one.txt", "@@ -1 +1 @@", "-old", "+new",
            "\\ No newline at end of file",
            "diff --git a/two.txt b/two.txt", "new file mode 100644", "--- /dev/null", "+++ b/two.txt", "@@ -0,0 +1,2 @@",
            "+first", "+second", ""])
        self.assertEqual(self.lines(diff), [("line", "one.txt", 1, "new"), ("line", "two.txt", 1, "first"), ("line", "two.txt", 2, "second")])

    def test_deleted_file_adds_nothing(self):
        diff = "\n".join(["diff --git a/gone.txt b/gone.txt", "deleted file mode 100644", "--- a/gone.txt", "+++ /dev/null",
                          "@@ -1,2 +0,0 @@", "-one", "-two", ""])
        self.assertEqual(self.lines(diff), [])

    def test_quoted_and_spaced_paths(self):
        self.assertEqual(push_check.header_path("+++ b/with space.txt\t"), "with space.txt")
        self.assertEqual(push_check.header_path('+++ "b/tab\\there \\"q\\".txt"'), 'tab\there "q".txt')
        self.assertEqual(push_check.header_path('+++ "b/\\345\\270\\263.txt"'), "\u5e33.txt")
        self.assertEqual(push_check.header_path("+++ b/\u5e33\u6236.txt"), "\u5e33\u6236.txt")
        self.assertIsNone(push_check.header_path("+++ /dev/null"))
        self.assertEqual(push_check.header_path('+++ "b/with \\"quote\\" and space.txt"\t'), 'with "quote" and space.txt')

    def test_unreadable_header_is_reported_and_blocks(self):
        for header in ("+++ somewhere/else.txt", '+++ "b/broken\\q.txt"', '+++ "b/unfinished', "+++ b/"):
            self.assertEqual(push_check.header_path(header), push_check.UNREADABLE, header)
        diff = "\n".join(["diff --git a/x b/x", "--- a/x", "+++ somewhere/else.txt", "@@ -0,0 +1 @@", "+acct# " + EIGHT, ""])
        report = []
        push_check.check_diff("abcd1234", diff, report)
        self.assertEqual([(level, rule) for level, rule, _, _ in report], [("block", "unreadable-diff"), ("block", "account-number")])
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(push_check.print_report(report, "1 commit(s)"), 1)
        self.assertIn("could not be read", err.getvalue())

    def test_added_line_without_a_file_and_a_broken_hunk_block(self):
        diff = "\n".join(["@@ -0,0 +1 @@", "+orphan", ""])
        self.assertEqual(self.lines(diff), [("unreadable", "+orphan")])
        diff = "\n".join(["diff --git a/x b/x", "--- a/x", "+++ b/x", "@@ broken @@", ""])
        self.assertEqual(self.lines(diff), [("unreadable", "@@ broken @@")])
        diff = "\n".join(["diff --git a/x b/x", "--- a/x", "+++ b/x", "@@ -1 +1,2 @@", "-old", "+new", "stray", ""])
        self.assertEqual(self.lines(diff), [("line", "x", 1, "new"), ("unreadable", "stray")])


class PushHookPaths(PushHook):
    """Real pushes with file names git quotes and with content that imitates diff headers."""

    def test_non_ascii_file_name(self):
        name = "\u5c0d\u5e33\u55ae.txt"
        self.commit(name, "RefNum " + WIRE + "\n", "second")
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(name + ":1", done.stderr)
        self.assertNotIn("unreadable-diff", done.stderr)

    def test_file_names_with_space_quote_and_tab(self):
        for index, name in enumerate(("with space.txt", 'with "quote".txt', "with\ttab.txt")):
            self.commit(name, "acct# " + EIGHT + "\n", "commit %d" % index)
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stderr.count("account-number"), 3, done.stderr)
        for name in ("with space.txt:1", 'with "quote".txt:1', "with\ttab.txt:1"):
            self.assertIn(name, done.stderr)
        self.assertNotIn("unreadable-diff", done.stderr)

    def test_quotepath_setting_of_the_user_does_not_matter(self):
        run(self.work, "git", "config", "core.quotepath", "true", env=self.env)
        run(self.work, "git", "config", "diff.noprefix", "true", env=self.env)
        self.commit("\u5e33\u6236.md", "card " + VISA + "\n", "second")
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("\u5e33\u6236.md:1", done.stderr)

    def test_content_that_imitates_headers_does_not_hide_later_lines(self):
        self.commit("list.md", "-- an old item\nkeep\n", "second")
        self.assertEqual(self.push().returncode, 0)
        run(self.work, "git", "fetch", "-q", "origin", env=self.env)
        self.commit("list.md", "++ a new item\nkeep\nacct# " + EIGHT + "\n", "third")
        done = self.push()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("list.md:3", done.stderr)
        self.assertNotIn("unreadable-diff", done.stderr)

    def test_clean_push_with_odd_names_passes(self):
        self.commit("\u5c0d\u5e33 \"\u55ae\".txt", "++ nothing special\n--- neither\n", "second")
        done = self.push()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("BLOCK", done.stderr)


class TextMode(unittest.TestCase):
    def test_text_file(self):
        with tempfile.TemporaryDirectory() as folder:
            body = Path(folder) / "body.md"
            body.write_text("## What\n\nacct# " + EIGHT + "\n", encoding="utf-8")
            done = run(folder, sys.executable, str(HERE / "push_check.py"), "--text", str(body))
            self.assertEqual(done.returncode, 1)
            self.assertIn("body.md:3", done.stderr)
            body.write_text("## What\n\nNothing to see.\n", encoding="utf-8")
            done = run(folder, sys.executable, str(HERE / "push_check.py"), "--text", str(body))
            self.assertEqual((done.returncode, done.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
