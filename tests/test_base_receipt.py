"""B4: receipts bind the starting revisions to evidence from the finished command."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRITER = ROOT / "harness" / "receipt.sh"


def receipt_base(row: dict) -> str | None:
    for key in ("git_base", "base_sha", "git_base_sha"):
        if key in row:
            return row[key]
    raise AssertionError("Receipt omitted the comparison base")


class WriterCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.repo),
            "TMPDIR": str(self.repo),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def record(
        self, base: str | None, action: str = ":", code: int = 23, *, warn: bool = False
    ) -> dict:
        env = dict(self.env)
        if base is not None:
            env["HARNESS_BASE_SHA"] = base
        directory = Path(env.get("HARNESS_DIR", self.repo / ".factory")) / "receipts"
        chain = directory / "chain.jsonl"
        before = chain.read_bytes() if chain.exists() else b""
        script = f'set -e\n{action}\necho "$1"\necho diagnostic >&2\nexit {code}'
        result = subprocess.run(
            ["bash", str(WRITER), "bash", "-c", script, "fixture", "two words"],
            cwd=self.repo, env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        if warn:
            self.assertIn("warning", result.stderr.lower())
        else:
            self.assertEqual(result.stderr, "")
        lines = chain.read_bytes().splitlines(keepends=True)
        self.assertEqual(b"".join(lines[:-1]), before)
        row = json.loads(lines[-1])
        self.assertEqual(result.stdout, f"{row['id']} exit={code}\n")
        self.assertEqual(row["exit"], code)
        log = directory / f"{row['id']}.log"
        self.assertEqual(log.read_bytes(), b"two words\ndiagnostic\n")
        self.assertEqual(row["log_digest"], hashlib.sha256(log.read_bytes()).hexdigest())
        if before:
            self.assertEqual(row["prev_hash"], json.loads(lines[-2])["hash"])
        body = {key: value for key, value in row.items() if key != "hash"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(row["hash"], hashlib.sha256(canonical).hexdigest())
        return row


class TestTransport(WriterCase):
    def test_default_storage_preserves_both_streams_and_status(self) -> None:
        first = self.record(None, code=0)
        second = self.record(None)
        self.assertNotEqual(first["id"], second["id"])
        self.assertIsNone(second["changed_paths"])
        self.assertIsNone(second["changed_paths_digest"])

    def test_explicit_empty_base_warns_even_outside_git(self) -> None:
        row = self.record("", warn=True)
        self.assertIsNone(receipt_base(row))
        self.assertIsNone(row["changed_paths"])
        self.assertIsNone(row["changed_paths_digest"])


class TestReceipt(WriterCase):
    def setUp(self) -> None:
        super().setUp()
        self.git("init", "-q")
        (self.repo / ".gitignore").write_text(".factory/\n")
        (self.repo / "alpha").write_text("initial\n")
        (self.repo / "beta file").write_text("initial\n")
        self.base = self.snapshot("initial")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True,
            capture_output=True, text=True,
        ).stdout.strip()

    def snapshot(self, label: str) -> str:
        self.git("add", "-A")
        self.git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", label)
        return self.git("rev-parse", "HEAD")

    def assert_unknown(self, row: dict) -> None:
        self.assertEqual(row["git_head"], self.base)
        self.assertIsNone(receipt_base(row))
        self.assertIsNone(row["changed_paths"])
        self.assertIsNone(row["changed_paths_digest"])

    def test_unset_base_is_quiet(self) -> None:
        self.assert_unknown(self.record(None, "touch extra"))

    def test_bad_base_warns_and_discards_paths(self) -> None:
        for base in ("", "not-a-commit", "f" * 40):
            with self.subTest(base=base):
                self.assert_unknown(self.record(base, "touch extra", warn=True))

    def test_comparison_failure_cannot_publish_partial_paths(self) -> None:
        # Leave an untracked candidate but make the tracked comparison impossible.
        tree = self.git("rev-parse", "HEAD^{tree}")
        action = f"touch extra && mv .git/objects/{tree[:2]}/{tree[2:]} .git/offline"
        row = self.record(self.base, action, warn=True)
        self.assert_unknown(row)

    def test_checkout_preserves_starting_head_but_replaces_path_evidence(self) -> None:
        (self.repo / "beta file").write_text("other\n")
        other = self.snapshot("other")
        self.git("checkout", "-q", "--detach", self.base)
        (self.repo / "alpha").write_text("start\n")
        start = self.snapshot("start")
        self.assertEqual(self.git("diff", "--name-only", self.base), "alpha")
        row = self.record(self.base, f"git checkout -q --detach {other}")
        self.assertEqual(self.git("rev-parse", "HEAD"), other)
        self.assertEqual(receipt_base(row), self.base)
        self.assertEqual(row["git_head"], start)
        self.assertEqual(row["changed_paths"], ["beta file"])
        self.assertIsNotNone(row["changed_paths_digest"])

    def test_clean_then_dirty_receipts_append_in_custom_directory(self) -> None:
        self.env["HARNESS_DIR"] = str(self.repo / ".git" / "custom evidence")
        clean = self.record(self.base, code=0)
        dirty = self.record(self.base, "echo edit > alpha && rm 'beta file' && touch extra")
        for row in (clean, dirty):
            self.assertEqual(receipt_base(row), self.base)
            self.assertEqual(row["git_head"], self.base)
            self.assertIsNotNone(row["changed_paths_digest"])
        self.assertEqual(clean["changed_paths"], [])
        self.assertCountEqual(dirty["changed_paths"], ["alpha", "beta file", "extra"])
        self.assertNotEqual(clean["changed_paths_digest"], dirty["changed_paths_digest"])
        self.assertNotEqual(clean["id"], dirty["id"])


def classify(recorded: dict, current: dict) -> str:
    """Call the public comparison on two independent evidence records."""
    for package in ("harness", "factory_core"):
        for module in ("receipt_freshness", "freshness", "base_receipt", "receipt"):
            if (ROOT / package / f"{module}.py").is_file():
                return importlib.import_module(f"{package}.{module}").freshness(recorded, current)
    raise AssertionError("Missing public receipt freshness helper")


class TestFreshness(unittest.TestCase):
    def setUp(self) -> None:
        self.evidence = {
            "git_base": "a" * 40,
            "git_head": "b" * 40,
            "dirty_digest": "c" * 64,
            "cmd": "check sample",
            "test_count": 7,
            "exit": 0,
        }

    def test_matching_failure_is_still_fresh(self) -> None:
        for code in (0, 23):
            with self.subTest(code=code):
                evidence = dict(self.evidence, exit=code)
                self.assertEqual(classify(evidence, evidence.copy()), "fresh")

    def test_each_changed_fact_is_stale(self) -> None:
        changes = {
            "git_base": "d" * 40,
            "git_head": "e" * 40,
            "dirty_digest": "f" * 64,
            "cmd": "check another",
            "test_count": 8,
            "exit": 23,
        }
        for key, value in changes.items():
            with self.subTest(key=key):
                changed = {**self.evidence, key: value}
                self.assertEqual(classify(self.evidence, changed), "stale")

    def test_incomplete_evidence_is_unknown(self) -> None:
        for key in self.evidence:
            with self.subTest(key=key):
                incomplete = self.evidence.copy()
                del incomplete[key]
                self.assertEqual(classify(incomplete, self.evidence), "unknown")
                self.assertEqual(classify(self.evidence, incomplete), "unknown")
                incomplete[key] = None
                self.assertEqual(classify(incomplete, incomplete.copy()), "unknown")

    def test_matching_malformed_values_cannot_establish_freshness(self) -> None:
        for key in self.evidence:
            with self.subTest(key=key):
                malformed = {**self.evidence, key: []}
                self.assertEqual(classify(malformed, malformed.copy()), "unknown")
