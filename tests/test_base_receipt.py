"""B4 — evidence belongs to the starting pair, even when the command fails.

Real Git histories supply the path oracle. The legacy wire conventions assumed
here are newline-joined paths and compact sorted JSON, both hashed with SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from harness.base_receipt import BaseReceipt, freshness

WRITER = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def address(body: dict) -> str:
    return digest(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())


class ReceiptCase(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.repo = self.root / "work"
        self.repo.mkdir()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root)}
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / ".gitignore").write_text(".factory/\n")
        self.first = self.commit("alpha", "one")
        self.middle = self.commit("beta file", "two")
        self.head = self.commit("alpha", "three")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, env=self.env, text=True, timeout=10
        ).strip()

    def commit(self, name, value):
        (self.repo / name).write_text(value)
        self.git("add", ".")
        self.git("commit", "-qm", value)
        return self.git("rev-parse", "HEAD")

    def record(self, base, *, code=0, action="", warning=False, default=False):
        env = dict(self.env)
        if base is not None:
            env["HARNESS_BASE_SHA"] = base
        if not default:
            env["HARNESS_DIR"] = str(self.root / "custom store")
        folder = Path(env.get("HARNESS_DIR", self.repo / ".factory")) / "receipts"
        chain = folder / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        previous = [json.loads(line) for line in before.splitlines()]
        script = f'{action}\necho "$1"\necho second >&2\nexit {code}'
        result = subprocess.run(
            ["bash", str(WRITER), "bash", "-ec", script, "probe", "first line"],
            cwd=self.repo, env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        after = chain.read_bytes()
        self.assertTrue(after.startswith(before))
        row = json.loads(after[len(before):])
        self.assertEqual(row["prev_hash"], previous[-1]["hash"] if previous else "0" * 64)
        self.assertEqual(row["hash"], address({k: v for k, v in row.items() if k != "hash"}))
        receipt_id = row["id"]
        self.assertTrue(receipt_id)
        self.assertNotIn(receipt_id, [old["id"] for old in previous])
        self.assertEqual(result.stdout.splitlines(), [f"{receipt_id} exit={code}"])
        self.assertEqual(row["exit"], code)
        log = folder / f"{receipt_id}.log"
        self.assertEqual(self.repo / row["log"], log)
        self.assertEqual(log.read_bytes(), b"first line\nsecond\n")
        self.assertEqual(row["log_digest"], digest(log.read_bytes()))
        self.assertEqual(row["git_head"], self.head)
        # Ignore platform interpreter diagnostics unrelated to receipt evidence.
        diagnostics = [
            line for line in result.stderr.lower().splitlines()
            if not line.startswith("python3: warning: confstr()")
        ]
        with self.subTest(signal="comparison warning"):
            self.assertEqual(any("warn" in line for line in diagnostics), warning, diagnostics)
        return row

    def evidence(self, row, base, paths):
        with self.subTest(field="base_sha"):
            self.assertIn("base_sha", row)
            self.assertEqual(row["base_sha"], base)
        self.assertEqual(row["changed_paths"], paths)
        expected = None if paths is None else digest("\n".join(paths).encode())
        self.assertEqual(row["changed_paths_digest"], expected)


class TestBaseReceipt(ReceiptCase):
    def test_same_head_different_bases_cannot_reuse_comparison(self):
        older = self.record(self.first)
        newer = self.record(self.middle)
        self.evidence(older, self.first, ["alpha", "beta file"])
        self.evidence(newer, self.middle, ["alpha"])

    def test_clean_is_empty_even_for_distinct_commits_with_equal_trees(self):
        prior = self.head
        self.git("commit", "--allow-empty", "-qm", "same tree")
        self.head = self.git("rev-parse", "HEAD")
        self.evidence(self.record(prior), prior, [])
        self.evidence(self.record(self.head), self.head, [])

    def test_starting_pair_survives_command_changing_head_and_base(self):
        self.assertEqual(self.git("diff", "--name-only", self.middle), "alpha")
        action = f"export HARNESS_BASE_SHA={self.head}\ngit checkout -q {self.first}"
        row = self.record(self.middle, action=action)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.first)
        # Checkout restores alpha and removes the file added in the middle commit.
        self.evidence(row, self.middle, ["beta file"])

    def test_equal_path_digests_do_not_make_distinct_bases_interchangeable(self):
        original = self.head
        self.git("commit", "--allow-empty", "-qm", "new base")
        alternate = self.git("rev-parse", "HEAD")
        self.head = self.commit("gamma", "four")
        self.evidence(self.record(original), original, ["gamma"])
        self.evidence(self.record(alternate), alternate, ["gamma"])

    def test_missing_base_does_not_guess_parent(self):
        self.evidence(self.record(None, default=True), None, None)

    def test_invalid_or_unavailable_commit_cannot_attest_paths(self):
        for base in ("", "bad-input", "d" * 40, self.git("rev-parse", "HEAD:alpha"),
                     self.git("rev-parse", "HEAD^{tree}")):
            with self.subTest(base=base):
                self.evidence(self.record(base, warning=True), None, None)

    def test_valid_commit_with_unavailable_tree_degrades_visibly(self):
        # Build an isolated commit whose tree object was never transferred.
        tree = "a" * 40
        identity = "fixture <fixture@example.invalid> 1700000000 +0000"
        data = f"tree {tree}\nauthor {identity}\ncommitter {identity}\n\nincomplete\n"
        base = subprocess.check_output(
            ["git", "hash-object", "-w", "-t", "commit", "--stdin"],
            cwd=self.repo, env=self.env, text=True, input=data, timeout=10,
        ).strip()
        self.assertEqual(self.git("cat-file", "-t", base), "commit")
        self.evidence(self.record(base, warning=True), None, None)

    def test_failed_git_diff_discards_partial_stdout(self):
        # Fault only the Git executable boundary. All object lookups remain real.
        shim = self.root / "git"
        shim.write_text(
            '#!/bin/sh\ncase " $* " in\n'
            '  *" diff "*) touch "$HOME/failed"; echo alpha; exit 42 ;;\n'
            'esac\nPATH="${PATH#*:}" exec git "$@"\n'
        )
        shim.chmod(0o755)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        row = self.record(self.first, code=23, warning=True)
        self.assertTrue((self.root / "failed").exists())
        self.evidence(row, None, None)

    def test_legacy_row_without_base_remains_linked(self):
        folder = self.root / "custom store" / "receipts"
        folder.mkdir(parents=True)
        legacy = {
            "id": "R-old", "git_head": self.first, "exit": 0, "prev_hash": "0" * 64,
            "changed_paths": None, "changed_paths_digest": None,
        }
        legacy["hash"] = address(legacy)
        (folder / "chain.jsonl").write_text(json.dumps(legacy) + "\n")
        self.evidence(self.record(self.middle), self.middle, ["alpha"])


class TestFreshness(unittest.TestCase):
    """B4, docs/BASE-RECEIPT.md — Comparing complete observations."""

    run_data = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "probe", 0, 23)

    def test_equal_evidence_is_fresh_even_for_zero_tests_or_failure(self):
        for width in (40, 64):
            for count in (0, 1, 500):
                for code in (-1, 0, 23):
                    run = BaseReceipt("a" * width, "b" * width, "c" * width, "probe", count, code)
                    saved = json.loads(json.dumps(asdict(run)))
                    self.assertEqual(freshness(saved, run), "fresh", saved)

    def test_no_single_field_change_can_reuse_evidence(self):
        alternatives = dict(base="d" * 40, head="e" * 40, tested_tree="f" * 40,
                            command="probe ", count=1, exit_code=0)
        for key, value in alternatives.items():
            with self.subTest(field=key):
                changed = replace(self.run_data, **{key: value})
                self.assertEqual(freshness(asdict(self.run_data), changed), "stale")
                self.assertEqual(freshness(asdict(changed), self.run_data), "stale")

    def test_invalid_fields_are_unknown_on_either_side_even_when_equal(self):
        class Text(str):
            pass

        ids = [None, "0" * 40, "A" * 40, "g" * 40, Text("a" * 40)]
        ids.extend("a" * width for width in (0, 39, 41, 63, 64, 65))
        invalid = {
            "base": ids, "head": ids, "tested_tree": ids,
            "command": [None, "", " \t", 1, Text("probe")],
            "count": [None, -1, False, 0.0, "0"],
            "exit_code": [None, True, 23.0, "23"],
        }
        saved = asdict(self.run_data)
        for key, values in invalid.items():
            for value in values:
                with self.subTest(field=key, value=value):
                    bad = {**saved, key: value}
                    current = BaseReceipt(**bad)
                    self.assertEqual(freshness(bad, self.run_data), "unknown")
                    self.assertEqual(freshness(saved, current), "unknown")
                    self.assertEqual(freshness(bad, current), "unknown")

    def test_incomplete_or_unexpected_objects_are_unknown(self):
        class Derived(BaseReceipt):
            pass

        class Key(str):
            pass

        class Mapping(dict):
            pass

        saved = asdict(self.run_data)
        for key in saved:
            partial = saved.copy()
            value = partial.pop(key)
            self.assertEqual(freshness(partial, self.run_data), "unknown")
            partial[Key(key)] = value
            self.assertEqual(freshness(partial, self.run_data), "unknown")
        for bad in (None, [], self.run_data, Mapping(saved), dict(saved, extra=1)):
            self.assertEqual(freshness(bad, self.run_data), "unknown")
        for current in (None, saved, Derived(**saved)):
            self.assertEqual(freshness(saved, current), "unknown")
