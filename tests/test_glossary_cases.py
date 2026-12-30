"""Run with python3 -B tests/test_glossary_cases.py."""

import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class GlossaryCases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "scripts").mkdir()
        (root / "docs").mkdir()
        self.checker = root / "scripts/check_glossary.py"
        repo = Path(__file__).resolve().parents[1]
        shutil.copyfile(repo / "scripts/check_glossary.py", self.checker)
        self.glossary = root / "docs/GLOSSARY.md"
        sources = ["def first(): return 1", "def second(): return 2"]
        (root / "sample.py").write_text("\n".join(sources), encoding="utf-8")
        self.entries = [
            f"- **{name}** — Example. Referent: `sample.py::{name}` @ sha256:"
            + hashlib.sha256(source.encode()).hexdigest()
            for name, source in zip(("first", "second"), sources)
        ]

    def check(self, expected):
        self.glossary.write_text("\n".join(self.entries), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(self.checker)], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected == 1:
            self.assertIn("term 'second'", result.stderr)
            self.assertIn("malformed", result.stderr)

    def test_two_entries(self):
        self.check(0)

    def test_referent_label_in_definition_prose(self):
        self.entries[1] = self.entries[1].replace(
            "Example.", "The label Referent: `name` identifies the target."
        )
        self.check(0)

    def test_short_digest(self):
        self.entries[1] = self.entries[1][:-1]
        self.check(1)

    def test_long_digest(self):
        self.entries[1] += "a"
        self.check(1)

    def test_correct_referent_cannot_hide_stale_referent(self):
        second = self.entries[1]
        binding = second[second.index(" Referent:") :]
        self.entries[1] = second[:-64] + "0" * 64 + binding
        self.check(1)

    def test_missing_referent(self):
        self.entries[1] = self.entries[1].split(" Referent:")[0]
        self.check(1)

    def test_empty_definition_without_trailing_space(self):
        self.entries[1] = "- **second** —"
        self.check(1)

    def test_prose(self):
        self.entries.insert(1, "See **second** for another example.")
        self.check(0)


if __name__ == "__main__":
    unittest.main()
