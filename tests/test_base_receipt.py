"""B4 freshness compares evidence independently of whether the command passed."""

import inspect
import sys
import unittest
from importlib import import_module
from pathlib import Path

# unittest discovery with safe-path enabled adds only the tests directory.
ROOT = str(Path(__file__).resolve().parents[1])


def evidence(fields):
    """Use the same value for ticket terminology and legacy JSON field names."""
    row = dict(fields)
    for name, source in {
        "git_base": "base_sha", "git_base_sha": "base_sha", "head_sha": "git_head",
        "tested_tree": "dirty_digest", "tree_digest": "dirty_digest",
        "command": "cmd", "exit_code": "exit",
    }.items():
        if source in fields:
            row[name] = fields[source]
    return row


def compare(recorded, current):
    """Bind the ticket's six facts to the public mapping or keyword interface."""
    recorded = evidence(recorded)
    current = evidence(current)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
        try:
            module = import_module("harness.base_receipt")
        finally:
            sys.path.remove(ROOT)
    else:
        module = import_module("harness.base_receipt")
    freshness = module.freshness
    params = list(inspect.signature(freshness).parameters.values())
    if len(params) == 2 and params[1].kind != inspect.Parameter.VAR_KEYWORD:
        if params[1].kind == inspect.Parameter.KEYWORD_ONLY:
            return freshness(recorded, **{params[1].name: current})
        return freshness(recorded, current)
    names = {"base": "base_sha", "head": "git_head", "tree": "dirty_digest"}
    values = {}
    for param in params[1:]:
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            values.update(current)
            continue
        key = param.name.removeprefix("current_").removeprefix("expected_")
        values[param.name] = current[names.get(key, key)]
    return freshness(recorded, **values)


class TestFreshness(unittest.TestCase):
    def setUp(self):
        self.row = {
            "base_sha": "a" * 40,
            "git_head": "b" * 40,
            "dirty_digest": "c" * 64,
            "cmd": "check sample",
            "test_count": 7,
            "exit": 0,
        }

    def test_equal_evidence_is_fresh(self):
        self.assertEqual(compare(self.row.copy(), self.row.copy()), "fresh")

    def test_matching_failure_is_fresh(self):
        """A nonzero exit cannot by itself turn a matching snapshot stale."""
        failed = dict(self.row, exit=17)
        self.assertEqual(compare(failed.copy(), failed.copy()), "fresh")

    def test_each_difference_alone_makes_evidence_stale(self):
        changes = {
            "base_sha": "d" * 40,
            "git_head": "e" * 40,
            "dirty_digest": "f" * 64,
            "cmd": "check other",
            "test_count": 8,
            "exit": 1,
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                current = {**self.row, field: value}
                self.assertEqual(compare(self.row.copy(), current), "stale")

    def test_legacy_receipt_cannot_establish_freshness(self):
        legacy = self.row.copy()
        del legacy["base_sha"]
        self.assertEqual(compare(legacy, self.row.copy()), "unknown")

    def test_null_base_cannot_establish_freshness(self):
        self.assertEqual(compare(dict(self.row, base_sha=None), self.row.copy()), "unknown")
