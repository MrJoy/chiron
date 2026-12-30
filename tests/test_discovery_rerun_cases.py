"""A failed inventory rerun must supersede the previous discovery receipt."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from harness import discovery_check


class DiscoveryRerunCases(unittest.TestCase):
    def test_invalid_stdout(self):
        self.check_rerun("import sys; sys.stdout.buffer.write(b'\\xff')")

    def test_invalid_stderr_with_valid_stdout(self):
        self.check_rerun(self.valid + "; import sys; sys.stderr.buffer.write(b'\\xff')")

    inventory = json.dumps({
        "schema_version": discovery_check.INVENTORY_SCHEMA,
        "tests": [{"module": "sample_test.py", "name": "sample"}],
    })
    valid = f"print({inventory!r})"

    def check_rerun(self, invalid):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = root / "files"
            files.mkdir()
            (files / "sample_test.py").touch()
            lanes = root / "tmux-lanes"
            lanes.mkdir()
            (lanes / "tester-launch.jsonl").write_text(json.dumps({
                "schema_version": discovery_check.FREEZE_SCHEMA,
                "export": {"files_directory": str(files)},
            }))
            strategy = root / "strategy.md"
            strategy.write_text("test-modules: *_test.py\n")
            candidate = "a" * 40
            receipt = discovery_check.receipt_path(root, "tester", candidate)
            common = ["--root", directory, "--candidate-sha", candidate,
                      "--strategy", str(strategy)]
            check = [*common, "--tree", directory, "--pattern", "*_test.py",
                     "--", sys.executable, "-c"]
            require = ["require", *common]

            # Keep the candidate fixed without creating a Git repository.
            with patch.object(discovery_check, "candidate_tree"), redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(discovery_check.main([*check, self.valid]), 0)
                self.assertTrue(receipt.is_file())
                self.assertEqual(discovery_check.main(require), 0)
                self.assertEqual(discovery_check.main([*check, invalid]), 70)
                self.assertIn("UTF-8", errors.getvalue())
                self.assertFalse(receipt.exists())
                self.assertEqual(discovery_check.main(require), 70)
                self.assertEqual(discovery_check.main([*check, self.valid]), 0)
                self.assertEqual(discovery_check.main(require), 0)
