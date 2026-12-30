"""B4 normative tests for BASE-RECEIPT.md, using disposable Git histories."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

WRITER = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def row_hash(row):
    fields = {k: v for k, v in row.items() if k != "hash"}
    return digest(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode())


class ReceiptCase(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.repo = Path(home.name) / "repo"
        self.repo.mkdir()
        self.env = {
            "HOME": home.name,
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / ".git/info/exclude").write_text("/.factory/\n/evidence/\n")
        (self.repo / "tracked").write_text("initial")
        self.git("add", "tracked")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "added").write_text("delta")
        self.git("add", "added")
        self.git("commit", "-qm", "head")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, env=self.env, text=True
        ).strip()

    def record(self, base, *args, code=0, output="", warning=False):
        env = dict(self.env)
        if base is not None:
            env["HARNESS_BASE_SHA"] = base
        folder = self.repo / env.get("HARNESS_DIR", ".factory") / "receipts"
        chain = folder / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        result = subprocess.run(
            ["bash", str(WRITER), *args], env=env, cwd=self.repo,
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        after = chain.read_bytes()
        self.assertTrue(after.startswith(before))
        row = json.loads(after[len(before):])
        self.assertEqual(result.stdout.strip(), f"{row['id']} exit={code}")
        self.assertEqual(row["exit"], code)
        self.assertEqual(row["git_head"], self.head)
        self.assertEqual((folder / f"{row['id']}.log").read_bytes(), output.encode())
        self.assertEqual(row["log_digest"], digest(output.encode()))
        self.assertEqual(row["hash"], row_hash(row))
        previous = json.loads(before.splitlines()[-1])["hash"] if before else "0" * 64
        self.assertEqual(row["prev_hash"], previous)
        # Apple's Python launcher can warn before the interpreter starts in a sandbox.
        stderr = "\n".join(
            line for line in result.stderr.splitlines()
            if "confstr() failed" not in line
        )
        if warning:
            self.assertRegex(stderr, r"(?i)warn")
        else:
            self.assertEqual(stderr, "")
        return row

    def known(self, row, base, paths):
        self.assertCountEqual(row["changed_paths"], paths)
        self.assertEqual(row["changed_paths_digest"], digest("\n".join(sorted(paths)).encode()))
        self.assertIn("base_sha", row)
        self.assertEqual(row["base_sha"], base)

    def unknown(self, row):
        for key in (
            "base_sha", "changed_paths", "changed_paths_digest",
            "disturbed_surface_ids", "surface_map_digest", "unmapped_paths",
        ):
            self.assertIn(key, row)
            self.assertIsNone(row[key], key)


class WriterTests(ReceiptCase):
    def test_diff_includes_committed_staged_unstaged_and_untracked_after_command(self):
        row = self.record(
            self.base, "bash", "-c",
            "echo x > staged && git add staged && rm tracked && echo y > 'new file'",
        )
        self.known(row, self.base, ["added", "staged", "tracked", "new file"])

    def test_moving_head_preserves_start_and_clean_final_tree(self):
        row = self.record(self.base, "git", "checkout", "-q", "--detach", self.base)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.known(row, self.base, [])

    def test_builtin_cannot_replace_supplied_base(self):
        row = self.record(self.base, "export", f"HARNESS_BASE_SHA={self.head}")
        self.known(row, self.base, ["added"])

    def test_unset_is_quiet_and_unknown(self):
        self.unknown(self.record(None, "printf", "quiet", output="quiet"))

    def test_invalid_unavailable_and_noncommit_warn(self):
        for base in (
            "", "HEAD", self.base[:12], self.base.upper(), "f" * 40,
            "0" * 40, "z" * 40, self.git("rev-parse", "HEAD^{tree}"),
        ):
            with self.subTest(base=base):
                self.unknown(self.record(base, "true", warning=True))

    def test_missing_base_tree_discards_untracked_results(self):
        tree = self.git("rev-parse", self.base + "^{tree}")
        (self.repo / ".git/objects" / tree[:2] / tree[2:]).unlink()
        self.assertEqual(self.git("cat-file", "-t", self.base), "commit")
        row = self.record(
            self.base, "bash", "-c", "touch extra; echo failed >&2; exit 23",
            code=23, output="failed\n", warning=True,
        )
        self.unknown(row)

    def test_failed_listing_discards_successful_diff_and_partial_listing(self):
        # Inject a failing external Git operation after emitting a real path.
        wrapper = self.repo.parent / "git"
        wrapper.write_text(
            '#!/bin/sh\ncase " $* " in\n'
            '  *" ls-files "*) echo extra; exit 9;;\nesac\n'
            'PATH=${PATH#*:}; export PATH; exec git "$@"\n'
        )
        wrapper.chmod(0o700)
        self.env["PATH"] = str(wrapper.parent) + os.pathsep + self.env["PATH"]
        self.unknown(self.record(self.base, "touch", "extra", warning=True))

    def test_legacy_row_keeps_original_hash_and_absent_base(self):
        old = self.record(None, "true")
        old.pop("base_sha", None)
        old["hash"] = row_hash(old)
        chain = self.repo / ".factory/receipts/chain.jsonl"
        chain.write_text(json.dumps(old) + "\n")
        self.known(self.record(self.head, "true"), self.head, [])


class Text(str):
    def __deepcopy__(self, memo):
        raise AssertionError("freshness copied an untrusted field")


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        from harness.base_receipt import BaseReceipt, freshness

        self.compare = freshness
        self.run = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "make test", 12, 0)
        self.saved = asdict(self.run)

    def test_matching_failed_empty_and_long_id_runs_are_fresh(self):
        for size in (40, 64):
            for count, code in ((12, 0), (0, 0), (0, 7), (2, -1)):
                run = replace(
                    self.run, base="a" * size, head="b" * size, tested_tree="c" * size,
                    count=count, exit_code=code,
                )
                self.assertEqual(self.compare(asdict(run), run), "fresh")

    def test_each_valid_difference_alone_is_stale(self):
        changes = dict(
            base="d" * 40, head="e" * 40, tested_tree="f" * 40,
            command="make test ", count=13, exit_code=1,
        )
        for key, value in changes.items():
            with self.subTest(key=key):
                self.assertEqual(self.compare(self.saved, replace(self.run, **{key: value})),
                                 "stale")
                self.assertEqual(self.compare({**self.saved, key: value}, self.run), "stale")

    def test_bad_field_on_either_side_overrides_differences(self):
        ids = ["0" * 40, "A" * 40, "g" * 40, "a" * 39, "a" * 41, "a" * 64, "a" * 40 + "\n"]
        cases = dict(
            base=ids, head=ids, tested_tree=ids, command=["", " \t\n", 1],
            count=[-1, True, 12.0, "12"], exit_code=[False, 0.0, "0"],
        )
        for key, values in cases.items():
            if isinstance(self.saved[key], str):
                values = [*values, Text(self.saved[key])]
            for value in [None, *values]:
                with self.subTest(key=key, value=value):
                    bad = {**self.saved, key: value}
                    current = replace(self.run, **{key: value})
                    self.assertEqual(self.compare(bad, self.run), "unknown")
                    self.assertEqual(self.compare(self.saved, current), "unknown")
                    self.assertEqual(self.compare(bad, current), "unknown")

    def test_incomplete_or_nonplain_records_are_unknown(self):
        class MappingSubclass(dict):
            pass

        class Derived(type(self.run)):
            pass

        for key in self.saved:
            partial = self.saved.copy()
            value = partial.pop(key)
            self.assertEqual(self.compare(partial, self.run), "unknown")
            partial[Text(key)] = value
            self.assertEqual(self.compare(partial, self.run), "unknown")
        for saved in (None, self.run, MappingSubclass(self.saved), dict(self.saved, extra=1)):
            self.assertEqual(self.compare(saved, self.run), "unknown")
        for current in (None, self.saved, Derived(**self.saved)):
            self.assertEqual(self.compare(self.saved, current), "unknown")
