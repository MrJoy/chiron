"""An unreadable inventory supersedes only the matching discovery receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DISCOVERY = Path(__file__).resolve().parents[1] / "harness" / "discovery_check.py"
MODULE = "tests/test_sum.py"
INVENTORY = json.dumps({
    "schema_version": "factory-test-inventory/1",
    "tests": [{"module": MODULE, "name": "test_sum"}],
}).encode()


class DiscoveryRerunTests(unittest.TestCase):
    def test_invalid_stdout_revokes_receipt(self) -> None:
        """A decoding crash must not leave the old success usable."""
        self.check_rerun(b"\xff", b"")

    def test_invalid_stderr_revokes_receipt(self) -> None:
        """Valid JSON on stdout must not hide unreadable stderr."""
        self.check_rerun(INVENTORY, b"\xff")

    def check_rerun(self, stdout: bytes, stderr: bytes) -> None:
        self.accept_inventory()
        # Preserve neighboring files independently of which slots require currently checks.
        neighbors = [
            self.receipt.with_name(f"tester-{'1' * 40}.json"),
            self.receipt.with_name(f"tester.r2-{self.sha}.json"),
        ]
        original = self.receipt.read_bytes()
        for path in neighbors:
            path.write_bytes(original)

        failed = self.discover(stdout, stderr)
        self.assertEqual(failed.returncode, 70, failed.stderr)
        self.assertEqual(
            failed.stderr.strip(), b"discovery-check: the inventory command output is not UTF-8"
        )
        self.assertFalse(self.receipt.exists())
        self.require_status(70)
        for path in neighbors:
            self.assertEqual(path.read_bytes(), original)
        self.accept_inventory()
        for path in neighbors:
            self.assertEqual(path.read_bytes(), original)

    def accept_inventory(self) -> None:
        result = self.discover(INVENTORY, b"")
        self.assertEqual(result.returncode, 0, result.stderr)
        printed = json.loads(result.stdout)
        self.assertEqual(printed["modules"], [MODULE])
        self.assertEqual(json.loads(self.receipt.read_bytes()), printed)
        self.require_status(0)

    def require_status(self, expected: int) -> None:
        result = self.cli("require", *self.common)
        self.assertEqual(result.returncode, expected, result.stderr)

    def discover(self, stdout: bytes, stderr: bytes) -> subprocess.CompletedProcess[bytes]:
        # A real zero-exit command emits exact bytes without editing the committed tree.
        runner = f"import os; os.write(1, {stdout!r}); os.write(2, {stderr!r})"
        return self.cli(*self.common, "--tree", str(self.tree), "--pattern", "tests/test_*.py",
                        "--", sys.executable, "-B", "-c", runner)

    def cli(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-B", str(DISCOVERY), *args], cwd=DISCOVERY.parents[1],
            env={**self.env, "PYTHONPATH": str(DISCOVERY.parents[1])},
            capture_output=True, timeout=30,
        )

    def setUp(self) -> None:
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        home = Path(workspace.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONUTF8": "1"}
        self.tree = home / "candidate"
        files = home / "freeze" / "files"
        for directory in (self.tree, files):
            module = directory / MODULE
            module.parent.mkdir(parents=True)
            module.write_text("def test_sum():\n    assert 1 + 2 == 3\n", encoding="utf-8")
        self.git("init", "--quiet")
        self.git("add", MODULE)
        self.git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--quiet", "-m", "fixture")
        self.sha = self.git("rev-parse", "HEAD")

        root = home / "run"
        journal = root / "tmux-lanes" / "tester-launch.jsonl"
        journal.parent.mkdir(parents=True)
        freeze = {"schema_version": "factory-tmux-lane-freeze/1",
                  "export": {"files_directory": str(files)}}
        journal.write_text(json.dumps(freeze) + "\n", encoding="utf-8")
        strategy = root / "artifacts" / "testing-strategy.md"
        strategy.parent.mkdir()
        strategy.write_text("test-modules: tests/test_*.py\n", encoding="utf-8")
        self.common = ["--root", str(root), "--candidate-sha", self.sha,
                       "--strategy", str(strategy)]
        self.receipt = root / "discovery" / f"tester-{self.sha}.json"

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.tree, env=self.env, check=True,
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
