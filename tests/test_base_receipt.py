import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import Lock

from harness.base_receipt import BaseReceipt, freshness


class BaseReceiptTests(unittest.TestCase):
    def test_writer_records_supplied_base_and_head(self) -> None:
        root = Path(__file__).resolve().parents[1]
        revisions = subprocess.check_output(
            ["git", "rev-list", "--max-count=2", "HEAD"], cwd=root, text=True
        ).splitlines()
        head, base = revisions[0], revisions[-1]
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                ["bash", "harness/receipt.sh", "printf", "1 passed in 0.01s\\n"],
                cwd=root,
                env={**os.environ, "HARNESS_DIR": directory, "HARNESS_BASE_SHA": base},
                check=True,
            )
            receipt = json.loads((Path(directory) / "receipts" / "chain.jsonl").read_text())
        self.assertEqual(receipt["test_count"], 1)
        self.assertEqual(receipt["git_head"], head)
        self.assertEqual(receipt.get("base_sha"), base)

    def test_writer_records_unknown_base_as_null(self) -> None:
        for base in (None, "", "main", "a" * 7, "z" * 40, "0" * 40, "b" * 40 + "\n"):
            with self.subTest(base=base), tempfile.TemporaryDirectory() as directory:
                env = {**os.environ, "HARNESS_DIR": directory}
                env.pop("HARNESS_BASE_SHA", None)
                if base is not None:
                    env["HARNESS_BASE_SHA"] = base
                subprocess.run(
                    ["bash", "harness/receipt.sh", "true"],
                    cwd=Path(__file__).resolve().parents[1],
                    env=env,
                    check=True,
                )
                row = json.loads((Path(directory) / "receipts" / "chain.jsonl").read_text())
                self.assertIsNone(row["base_sha"])

    def setUp(self) -> None:
        self.current = BaseReceipt("a" * 40, "b" * 40, "c" * 40, "make test", 12, 0)
        self.saved = json.loads(json.dumps(asdict(self.current)))

    def test_round_trip(self) -> None:
        self.assertEqual(freshness(self.saved, self.current), "fresh")

    def test_64_digit_round_trip(self) -> None:
        current = replace(self.current, base="a" * 64, head="b" * 64, tested_tree="c" * 64)
        saved = json.loads(json.dumps(asdict(current)))
        self.assertEqual(freshness(saved, current), "fresh")

    def test_mixed_width_ids(self) -> None:
        for key in ("base", "head", "tested_tree"):
            with self.subTest(key=key):
                mixed = replace(self.current, **{key: "d" * 64})
                self.assertEqual(freshness(asdict(mixed), mixed), "unknown")

    def test_uncopyable_current_field(self) -> None:
        invalid = replace(self.current, command=Lock())
        self.assertEqual(freshness(self.saved, invalid), "unknown")

    def test_matching_subclass_fields(self) -> None:
        @dataclass(frozen=True)
        class ExtendedReceipt(BaseReceipt):
            extra: str = "extra"

        extended = ExtendedReceipt(**self.saved)
        self.assertEqual(freshness(asdict(extended), extended), "unknown")

    def test_moved_base_with_same_head_and_tree(self) -> None:
        self.assertEqual(freshness(self.saved, replace(self.current, base="d" * 40)), "stale")

    def test_prefix_equality_cannot_hide_different_strings(self) -> None:
        class PrefixString(str):
            def __eq__(self, other: object) -> bool:
                return isinstance(other, str) and self[:7] == other[:7]

        for key in ("base", "head", "tested_tree", "command"):
            with self.subTest(key=key):
                original = self.saved[key]
                changed = PrefixString(original[:7] + "f" * (len(original) - 7))
                current = replace(self.current, **{key: changed})
                self.assertEqual(freshness(self.saved, current), "unknown")
                self.assertEqual(freshness({**self.saved, key: changed}, self.current), "unknown")

    def test_saved_object_and_keys_must_be_plain_types(self) -> None:
        class CustomDict(dict):
            pass

        class CustomKey(str):
            pass

        self.assertEqual(freshness(CustomDict(self.saved), self.current), "unknown")
        saved = {CustomKey(key): value for key, value in self.saved.items()}
        self.assertEqual(freshness(saved, self.current), "unknown")

    def test_another_head(self) -> None:
        self.assertEqual(freshness(self.saved, replace(self.current, head="d" * 40)), "stale")

    def test_other_differences(self) -> None:
        for key, value in dict(tested_tree="d" * 40, command="make lint", count=11,
                               exit_code=1).items():
            with self.subTest(key=key):
                self.assertEqual(freshness({**self.saved, key: value}, self.current), "stale")

    def test_each_missing_field(self) -> None:
        for key in self.saved:
            with self.subTest(key=key):
                partial = self.saved.copy()
                del partial[key]
                self.assertEqual(freshness(partial, self.current), "unknown")

    def test_each_missing_current_field(self) -> None:
        for key in self.saved:
            with self.subTest(key=key):
                current = replace(self.current)
                del vars(current)[key]
                self.assertEqual(freshness(self.saved, current), "unknown")

    def test_invalid_evidence(self) -> None:
        for change in ({"base": "main"}, {"head": "0" * 40}, {"tested_tree": None},
                       {"command": " "}, {"count": -1}, {"count": 12.0},
                       {"exit_code": False}, {"merge": True}):
            with self.subTest(change=change):
                self.assertEqual(freshness({**self.saved, **change}, self.current), "unknown")
        self.assertEqual(freshness(None, self.current), "unknown")

    def test_invalid_current_even_if_equal(self) -> None:
        invalid = replace(self.current, base="")
        self.assertEqual(freshness(asdict(invalid), invalid), "unknown")

    def test_fresh_failure_is_only_an_observation(self) -> None:
        failed = replace(self.current, count=0, exit_code=2)
        self.assertEqual(freshness(asdict(failed), failed), "fresh")


class TestFreshness(unittest.TestCase):
    def setUp(self):
        self.row = {
            "base": "a" * 40,
            "head": "b" * 40,
            "tested_tree": "c" * 40,
            "command": "check sample",
            "count": 7,
            "exit_code": 0,
        }

    def test_equal_evidence_is_fresh(self):
        self.assertEqual(freshness(self.row.copy(), BaseReceipt(**self.row)), "fresh")

    def test_matching_failure_is_fresh(self):
        """A nonzero exit cannot by itself turn a matching snapshot stale."""
        failed = dict(self.row, exit_code=17)
        self.assertEqual(freshness(failed.copy(), BaseReceipt(**failed)), "fresh")

    def test_each_difference_alone_makes_evidence_stale(self):
        changes = {
            "base": "d" * 40,
            "head": "e" * 40,
            "tested_tree": "f" * 40,
            "command": "check other",
            "count": 8,
            "exit_code": 1,
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                current = {**self.row, field: value}
                self.assertEqual(freshness(self.row.copy(), BaseReceipt(**current)), "stale")

    def test_legacy_receipt_cannot_establish_freshness(self):
        legacy = self.row.copy()
        del legacy["base"]
        self.assertEqual(freshness(legacy, BaseReceipt(**self.row)), "unknown")

    def test_null_base_cannot_establish_freshness(self):
        saved = dict(self.row, base=None)
        self.assertEqual(freshness(saved, BaseReceipt(**self.row)), "unknown")
