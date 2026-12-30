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
                member.name, member.commit, generation=self.group.generation, ready=False
            ).ready)

    def test_interface_invalidates_even_independent_peer(self) -> None:
        current = self.group.advance("api", B, ["schema.json"])
        self.assertEqual({m.name for m in current.members if m.stale}, {"client", "docs"})
        self.assertTrue(self.group.ready)
        current = current.record_review("api", B, generation=current.generation, ready=True)
        self.assertFalse(current.ready)
        current = current.advance("api", C, ["notes"])
        current = current.record_review("api", C, generation=current.generation, ready=True)
        current = current.record_review("client", B, generation=current.generation, ready=True)
        self.assertFalse(current.ready)
        current = current.record_review("docs", C, generation=current.generation, ready=True)
        self.assertTrue(current.ready)

    def test_invalid_commit_preserves_changed_files_for_retry(self) -> None:
        files = iter(["schema.json"])
        with self.assertRaises(ValueError):
            self.group.advance("api", "bad", files)

        current = self.group.advance("api", B, files)
        self.assertEqual({m.name for m in current.members if m.stale}, {"client", "docs"})
        reviewed = current.record_review("api", B, generation=current.generation, ready=True)
        self.assertFalse(reviewed.ready)

    def test_invalid_diff_retry_cannot_approve_only_the_suffix(self) -> None:
        files = iter(["schema.json", "", "notes"])
        with self.assertRaises(ValueError):
            self.group.advance("api", B, files)
        with self.assertRaises(ValueError):
            self.group.advance("api", B, files)

        current = self.group.advance("api", B, iter(["schema.json", "notes"]))
        reviewed = current.record_review("api", B, generation=current.generation, ready=True)
        self.assertFalse(reviewed.ready)

    def test_private_change_requires_only_new_pin_review(self) -> None:
        current = self.group.advance("api", C, ["other/schema.json"])
        self.assertFalse(current.ready)
        with self.assertRaises(ValueError):
            current.record_review("api", A, generation=current.generation, ready=True)
        current = current.record_review("api", C, generation=current.generation, ready=True)
        self.assertTrue(current.ready)

    def test_unknown_member(self) -> None:
        with self.assertRaises(ValueError):
            ChangeSet((Member("one", A, ("missing",)),))
        with self.assertRaises(ValueError):
            self.group.advance("missing", C, [])
        with self.assertRaises(ValueError):
            self.group.record_review("missing", C, generation=self.group.generation, ready=True)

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

    def test_delayed_review_for_unchanged_peer(self) -> None:
        pending = self.group.generation
        current = self.group.advance("api", B, ["schema.json"])
        fresh = current.generation
        current = current.record_review("api", B, generation=fresh, ready=True)
        current = current.record_review("docs", C, generation=fresh, ready=True)
        with self.assertRaisesRegex(ValueError, "generation"):
            current.record_review("client", B, generation=pending, ready=True)
        self.assertFalse(current.ready)
        self.assertTrue(current.record_review("client", B, generation=fresh, ready=True).ready)

    def test_rename_by_peer_and_later_edit(self) -> None:
        moved = self.group.advance(
            "client", C, ["schema.json", "new.json"], interfaces={"api": ("new.json",)}
        )
        self.assertEqual({m.name for m in moved.members if m.stale}, {"api", "docs"})
        for member in moved.members:
            moved = moved.record_review(
                member.name, member.commit, generation=moved.generation, ready=True
            )
        self.assertTrue(moved.ready)
        edited = moved.advance("api", B, ["new.json"])
        self.assertEqual({m.name for m in edited.members if m.stale}, {"client", "docs"})
        unrelated = moved.advance("api", B, ["schema.json"])
        self.assertFalse(any(m.stale for m in unrelated.members))

    def test_match_paths_by_repository(self) -> None:
        group = ChangeSet((
            Member("one", A, interfaces=("contract",), repository="alpha"),
            Member("two", B, repository="alpha"),
            Member("three", C, repository="beta"),
        ))
        local = group.advance("two", A, ["contract"])
        self.assertEqual({m.name for m in local.members if m.stale}, {"one", "three"})
        remote = group.advance("three", A, ["contract"])
        self.assertFalse(any(m.stale for m in remote.members))
        for owner in ("missing", "three"):
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                group.advance("two", A, [], interfaces={owner: ()})

    def test_conflicting_retry_cannot_replace_terminal_result(self) -> None:
        generation = self.group.generation
        for result in (False, True):
            with self.subTest(result=result):
                current = self.group.record_review("api", A, generation=generation, ready=result)
                retry = current.record_review("api", A, generation=generation, ready=result)
                self.assertEqual(retry.ready, result)
                with self.assertRaises(ValueError):
                    retry.record_review("api", A, generation=generation, ready=not result)
                moved = retry.advance("docs", B, ["notes"])
                moved = moved.record_review("docs", B, generation=moved.generation, ready=True)
                moved = moved.record_review("api", A, generation=moved.generation, ready=True)
                self.assertTrue(moved.ready)

    def test_invalid_diff_and_interface_paths(self) -> None:
        for files in ("schema.json", b"schema.json", [b"schema.json"], [""], [1]):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.group.advance("api", B, files)
        for path in (
            b"schema.json", 1, "", " ", "/schema.json", "./schema.json", "a/../schema.json",
            "a//schema.json", "a/.", "a/", "a\0b", "C:/schema.json", "a\\schema.json",
        ):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.group.advance("api", B, iter(["notes", path]))
                with self.assertRaises(ValueError):
                    Member("api", A, interfaces=(path,))
                with self.assertRaises(ValueError):
                    self.group.advance("api", B, [], interfaces={"api": (path,)})
