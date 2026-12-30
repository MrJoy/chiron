"""A valid glossary entry must never hide an invalid neighbor."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path("scripts/check_glossary.py")
LOW = "def floor_value():\n    return 2"
HIGH = "def ceiling_value():\n    return 9"
FIRST = (
    "- **lower bound** — Smallest allowed value. Referent: "
    f"`limits.py::floor_value` @ sha256:{hashlib.sha256(LOW.encode()).hexdigest()}"
)
DEFINITION = "- **upper bound** — Largest allowed value."
SECOND = (
    f"{DEFINITION} Referent: `limits.py::ceiling_value` "
    f"@ sha256:{hashlib.sha256(HIGH.encode()).hexdigest()}"
)


def snapshot(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class GlossaryCases(unittest.TestCase):
    def run_checker(self, *lines: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "docs").mkdir()
            shutil.copyfile(Path(__file__).resolve().parents[1] / CHECKER, root / CHECKER)
            (root / "limits.py").write_text(f"{LOW}\n\n\n{HIGH}\n", encoding="utf-8")
            (root / "docs/GLOSSARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
            before = snapshot(root)
            result = subprocess.run(
                [sys.executable, "-B", str(CHECKER)],
                cwd=root,
                env={"PATH": os.defpath, "HOME": directory},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(snapshot(root), before)
            return result

    def assert_accepted(self, *lines: str) -> None:
        result = self.run_checker(*lines)
        self.assertEqual(result.returncode, 0, result)
        self.assertRegex(result.stdout, r"\bGREEN\b")
        self.assertNotRegex(result.stdout + "\n" + result.stderr, r"\bRED\b")

    def assert_rejected(self, term: str, *lines: str) -> None:
        result = self.run_checker(*lines)
        self.assertEqual(result.returncode, 1, result)
        self.assertRegex(result.stderr, r"\bRED\b")
        self.assertIn(term, result.stderr.lower())
        self.assertRegex(result.stderr.lower(), r"referent|digest|sha256|stale")
        self.assertNotRegex(result.stdout + "\n" + result.stderr, r"\bGREEN\b")

    def test_two_correct_source_digests_pass(self) -> None:
        self.assert_accepted(FIRST, SECOND)

    def test_explanatory_prose_is_not_a_definition(self) -> None:
        self.assert_accepted(
            "# Limits", "", FIRST, "", "Both **bounds** are inclusive.", "", SECOND
        )

    def test_short_second_digest_cannot_disappear(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND[:-1])

    def test_missing_referent_cannot_disappear(self) -> None:
        self.assert_rejected("upper bound", FIRST, DEFINITION)

    def test_invalid_first_entry_cannot_borrow_next_binding(self) -> None:
        self.assert_rejected("lower bound", FIRST.split(" Referent:")[0], SECOND)

    def test_non_hex_digit_fails_even_at_correct_length(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND[:-1] + "z")

    def test_extra_hex_digit_cannot_pass_as_valid_prefix(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND + "0")

    def test_digest_of_different_function_is_stale(self) -> None:
        wrong = SECOND.split("sha256:")[0] + "sha256:" + hashlib.sha256(LOW.encode()).hexdigest()
        self.assert_rejected("upper bound", FIRST, wrong)


if __name__ == "__main__":
    unittest.main()
