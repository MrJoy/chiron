"""Joint readiness must survive neither a moved pin nor a stale peer review."""

import unittest

from harness.change_set import ChangeSet, Member

A, B, C = "a" * 40, "b" * 40, "c" * 64


class ChangeSetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.group = ChangeSet((
            Member("client", B, depends_on=("api",), ready=True),
            Member("api", A, interfaces=("schema.json",), ready=True),
            Member("docs", C, ready=True),
        ))

    def test_order_and_pins(self) -> None:
        pins = {m.name: m.commit for m in self.group.members}
        self.assertEqual(pins, {"api": A, "client": B, "docs": C})
        self.assertLess(list(pins).index("api"), list(pins).index("client"))
        self.assertTrue(self.group.ready)

    def test_every_member_required(self) -> None:
        for member in self.group.members:
            self.assertFalse(self.group.record_review(
                member.name, member.commit, ready=False
            ).ready)

    def test_interface_invalidates_even_independent_peer(self) -> None:
        current = self.group.advance("api", B, ["schema.json"])
        self.assertEqual({m.name for m in current.members if m.stale}, {"client", "docs"})
        self.assertTrue(self.group.ready)
        current = current.record_review("api", B, ready=True)
        self.assertFalse(current.ready)
        current = current.advance("api", C, ["notes"])
        current = current.record_review("api", C, ready=True)
        current = current.record_review("client", B, ready=True)
        self.assertFalse(current.ready)
        self.assertTrue(current.record_review("docs", C, ready=True).ready)

    def test_private_change_requires_only_new_pin_review(self) -> None:
        current = self.group.advance("api", C, ["other/schema.json"])
        self.assertFalse(current.ready)
        with self.assertRaises(ValueError):
            current.record_review("api", A, ready=True)
        self.assertTrue(current.record_review("api", C, ready=True).ready)

    def test_unknown_member(self) -> None:
        with self.assertRaises(ValueError):
            ChangeSet((Member("one", A, ("missing",)),))
        with self.assertRaises(ValueError):
            self.group.advance("missing", C, [])
        with self.assertRaises(ValueError):
            self.group.record_review("missing", C, ready=True)

    def test_cycles(self) -> None:
        with self.assertRaises(ValueError):
            ChangeSet((Member("one", A, ("two",)), Member("two", B, ("one",))))
        with self.assertRaises(ValueError):
            ChangeSet((Member("one", A, ("one",)),))

    def test_empty_and_duplicate(self) -> None:
        with self.assertRaises(ValueError):
            ChangeSet(())
        with self.assertRaises(ValueError):
            ChangeSet((Member("one", A), Member("one", B)))

    def test_invalid_pins(self) -> None:
        for pin in ("main", "abc1234", "0" * 40, "z" * 40, A + "a", A):
            with self.subTest(pin=pin), self.assertRaises(ValueError):
                self.group.advance("api", pin, [])
