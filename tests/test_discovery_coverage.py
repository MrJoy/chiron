"""A narrow discovery pattern cannot omit frozen Strategy modules."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from harness import discovery_check as discovery


class DiscoveryCoverage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        files = self.root / "files"
        (files / "tests").mkdir(parents=True)
        self.a = {"module": "tests/a.py", "name": "R1"}
        self.b = {"module": "tests/b.py", "name": "another test"}
        for test in (self.a, self.b):
            (files / test["module"]).touch()
        journal = self.root / "tmux-lanes" / "tester-launch.jsonl"
        journal.parent.mkdir()
        journal.write_text(json.dumps({"schema_version": discovery.FREEZE_SCHEMA,
                                       "export": {"files_directory": str(files)}}))
        self.strategy = self.root / "strategy.md"
        self.strategy.write_text("planned-case: R1 Critical\ntest-modules: tests/*.py\n")
        self.candidate = "a" * 40
        self.receipt = discovery.receipt_path(self.root, "tester", self.candidate)

    def discover(self, tests, skipped=()):
        inventory = json.dumps({"schema_version": discovery.INVENTORY_SCHEMA,
                                "tests": tests, "skipped": skipped})
        self.errors = io.StringIO()
        with patch.object(discovery, "candidate_tree"), redirect_stdout(io.StringIO()), \
                redirect_stderr(self.errors):
            return discovery.main([
                "--root", str(self.root), "--tree", str(self.root),
                "--candidate-sha", self.candidate, "--strategy", str(self.strategy),
                "--pattern", "tests/a.py", "--", sys.executable, "-c",
                "import sys; print(sys.argv[1])", inventory])

    def require(self):
        return discovery.require(self.root, self.candidate, self.strategy)

    def assert_missing_b(self, skipped=()):
        self.assertEqual(self.discover([self.a], skipped), 70)
        self.assertIn("tests/b.py", self.errors.getvalue())
        self.assertFalse(self.receipt.exists())
        with self.assertRaises(discovery.DiscoveryError):
            self.require()

    def test_partial_inventory(self):
        self.assert_missing_b()

    def test_complete_inventory(self):
        self.assertEqual(self.discover([self.a, self.b]), 0)
        modules = json.loads(self.receipt.read_text())["modules"]
        self.assertEqual(modules, ["tests/a.py", "tests/b.py"])
        self.assertEqual(self.require(), ["tester"])

    def test_skipped_only_invalidates_previous_receipt(self):
        self.assertEqual(self.discover([self.a, self.b]), 0)
        self.assert_missing_b([self.b])

    def test_separate_globs(self):
        self.strategy.write_text("planned-case: R1 Critical\ntest-modules: tests/a.py\n"
                                 "test-modules: tests/b.py\n")
        self.assert_missing_b()
        self.assertEqual(self.discover([self.a, self.b]), 0)
        self.assertEqual(self.require(), ["tester"])

    def test_old_partial_receipt(self):
        self.assertEqual(self.discover([self.a, self.b]), 0)
        receipt = json.loads(self.receipt.read_text())
        receipt["modules"] = ["tests/a.py"]
        self.receipt.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(discovery.DiscoveryError, "modules"):
            self.require()

    def test_unreadable_subdirectory_blocks_discovery_and_require(self):
        files = self.root / "files"
        sub = files / "tests/sub"
        sub.mkdir()
        self.b["module"] = "tests/sub/b.py"
        (files / "tests/b.py").rename(files / self.b["module"])
        self.assertEqual(self.discover([self.a, self.b]), 0)
        receipt = json.loads(self.receipt.read_text())
        receipt["modules"] = ["tests/a.py"]
        self.receipt.write_text(json.dumps(receipt))

        scandir = os.scandir

        def deny_subdirectory(path):
            if not isinstance(path, int) and Path(path) == sub:
                raise PermissionError(13, "Permission denied", str(sub))
            return scandir(path)

        with ExitStack() as stack:
            stack.enter_context(patch("os.scandir", deny_subdirectory))
            # Older pathlib versions cache scandir on the path accessor.
            accessor = getattr(sub, "_accessor", None)
            if accessor is not None:
                stack.enter_context(patch.object(accessor, "scandir", deny_subdirectory))
            with self.subTest("existing partial receipt"):
                with self.assertRaises(discovery.DiscoveryError):
                    self.require()
            with self.subTest("new partial inventory"):
                self.assertEqual(self.discover([self.a]), 70)
                self.assertIn("tests/sub", self.errors.getvalue())
                self.assertFalse(self.receipt.exists())
