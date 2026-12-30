"""C7 / T-F6. Only reviews of the current pins and assessments can establish readiness."""

import sys
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from itertools import count, product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import UUID

# Standalone unittest discovery lacks the repository root under safe-path mode.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import harness.change_set as change_set
finally:
    sys.path.pop(0)

BASE = "a" * 40
CLIENT = "b" * 40
NEXT = "c" * 40
LAST = "d" * 40
API = "api/schema.json"
REPLACEMENT = "api/next.json"
INTERNAL = "src/cache.py"


def generations():
    return (UUID(int=i, version=4) for i in count(1))


def pair(factory=None, *, prerequisites=(), client_dependencies=("schema",)):
    """Supply the dependent first so input order cannot satisfy the ordering check."""
    members = (
        change_set.Member(
            name="client",
            repo="lab/client",
            commit=CLIENT,
            depends_on=client_dependencies,
            interfaces=(),
        ),
        change_set.Member(
            name="schema",
            repo="lab/schema",
            commit=BASE,
            depends_on=prerequisites,
            interfaces=(API,),
        ),
    )
    return change_set.ChangeSet(members, generation_factory=factory or generations().__next__)


def member(snapshot, name):
    return next(item for item in snapshot.members if item.name == name)


def decide(snapshot, name, ready=True):
    current = member(snapshot, name)
    return snapshot.record_review(
        name, current.commit, generation=current.generation, ready=ready
    )


def approved(snapshot):
    return decide(decide(snapshot, "schema"), "client")


class ChangeSetTests(TestCase):
    def test_dependency_order_and_exact_pins(self):
        self.assertEqual(
            [(item.name, item.commit) for item in pair().members],
            [("schema", BASE), ("client", CLIENT)],
        )

    def test_impossible_dependency_orders_are_rejected(self):
        with self.assertRaises(ValueError):
            pair(prerequisites=("client",))
        with self.assertRaises(ValueError):
            pair(client_dependencies=("missing",))
        with self.assertRaises(ValueError):
            pair(client_dependencies=("client",))

    def test_only_unanimous_approval_in_either_order_is_ready(self):
        for first, second in (("schema", "client"), ("client", "schema")):
            for left, right in product((False, True), repeat=2):
                with self.subTest(first=first, left=left, right=right):
                    original = pair()
                    partial = decide(original, first, left)
                    result = decide(partial, second, right)
                    self.assertIs(original.ready, False)
                    self.assertIs(partial.ready, False)
                    self.assertIs(result.ready, left and right)

    def test_opposite_decision_cannot_overwrite_a_recorded_result(self):
        for vote in (True, False):
            with self.subTest(vote=vote):
                result = decide(decide(pair(), "schema"), "client", vote)
                with self.assertRaises(ValueError):
                    decide(result, "client", not vote)
                self.assertIs(result.ready, vote)

    def test_reopen_blocks_immediately_and_rejects_previous_generation(self):
        before = approved(pair())
        previous = member(before, "client").generation
        pending = before.reopen_review("client")
        self.assertIs(before.ready, True)
        self.assertIs(pending.ready, False)
        self.assertNotEqual(member(pending, "client").generation, previous)
        with self.assertRaises(ValueError):
            pending.record_review("client", CLIENT, generation=previous, ready=True)
        self.assertIs(decide(pending, "client").ready, True)

    def test_sibling_assessments_of_same_pin_cannot_exchange_results(self):
        before = approved(pair())
        left = before.reopen_review("client")
        right = before.reopen_review("client")
        other = member(left, "client").generation
        with self.assertRaises(ValueError):
            right.record_review("client", CLIENT, generation=other, ready=True)
        self.assertIs(right.ready, False)
        self.assertIs(decide(right, "client").ready, True)

    def test_internal_advance_requires_only_new_pin_approval(self):
        before = approved(pair())
        after = before.advance("schema", NEXT, [INTERNAL])
        self.assertIs(before.ready, True)
        self.assertEqual(member(before, "schema").commit, BASE)
        self.assertEqual(member(after, "schema").commit, NEXT)
        self.assertIs(after.ready, False)
        current = member(after, "schema").generation
        with self.assertRaises(ValueError):
            after.record_review("schema", BASE, generation=current, ready=True)
        self.assertIs(decide(after, "schema").ready, True)

    def test_return_to_original_commit_does_not_revive_old_assessment(self):
        before = pair()
        old = member(before, "schema").generation
        moved = before.advance("schema", NEXT, [INTERNAL])
        returned = moved.advance("schema", BASE, [INTERNAL])
        with self.assertRaises(ValueError):
            returned.record_review("schema", BASE, generation=old, ready=True)
        self.assertIs(approved(returned).ready, True)

    def test_interface_change_invalidates_even_an_unchanged_peer_pin(self):
        before = approved(pair())
        stale = member(before, "client").generation
        after = before.advance("schema", NEXT, iter([INTERNAL, API]))
        self.assertIs(after.ready, False)
        self.assertEqual(member(after, "client").commit, CLIENT)
        self.assertIs(decide(after, "client").ready, False)
        partial = decide(after, "schema")
        self.assertIs(partial.ready, False)
        with self.assertRaises(ValueError):
            partial.record_review("client", CLIENT, generation=stale, ready=True)
        self.assertIs(decide(partial, "client").ready, True)
        self.assertIs(before.ready, True)

    def test_replacement_invalidates_peers_and_controls_future_diffs(self):
        changed = approved(pair()).advance("schema", NEXT, [INTERNAL], interfaces=[REPLACEMENT])
        partial = decide(changed, "schema")
        self.assertIs(partial.ready, False)
        reviewed = decide(partial, "client")
        self.assertIs(reviewed.ready, True)
        retired = reviewed.advance("schema", LAST, [API])
        self.assertIs(decide(retired, "schema").ready, True)
        active = reviewed.advance("schema", LAST, [REPLACEMENT])
        self.assertIs(decide(active, "schema").ready, False)

    def test_foreign_declaration_rejected_before_reading_diff(self):
        diff = iter([INTERNAL])
        before = approved(pair())
        with self.assertRaises(ValueError):
            before.advance("schema", NEXT, diff, interfaces=["lab/client:api/next.json"])
        self.assertEqual(list(diff), [INTERNAL])
        self.assertIs(before.ready, True)

    def test_exhausted_diff_cannot_stand_for_an_explicit_empty_diff(self):
        before = approved(pair())
        diff = iter([API])
        next(diff)
        with self.assertRaises(ValueError):
            before.advance("schema", NEXT, diff)
        after = before.advance("schema", NEXT, [])
        self.assertIs(after.ready, False)
        self.assertIs(decide(after, "schema").ready, True)

    def test_unknown_member_rejected_by_all_transitions(self):
        state = pair()
        generation = member(state, "schema").generation
        with self.assertRaises(ValueError):
            state.reopen_review("missing")
        with self.assertRaises(ValueError):
            state.advance("missing", NEXT, [INTERNAL])
        with self.assertRaises(ValueError):
            state.record_review("missing", BASE, generation=generation, ready=True)

    def test_invalid_pin_and_paths_fail_closed(self):
        state = approved(pair())
        with self.assertRaises(ValueError):
            state.advance("schema", "", [INTERNAL])
        for path in ("", "../escape", "/absolute"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                state.advance("schema", NEXT, [path])
        self.assertIs(state.ready, True)

    def test_non_boolean_approval_is_invalid(self):
        state = decide(pair(), "schema")
        with self.assertRaises(ValueError):
            decide(state, "client", "yes")
        self.assertIs(state.ready, False)

    def test_caller_cannot_rewrite_a_snapshot_pin(self):
        state = approved(pair())
        with self.assertRaises((AttributeError, TypeError)):
            member(state, "schema").commit = NEXT
        self.assertEqual(member(state, "schema").commit, BASE)
        self.assertIs(state.ready, True)

    def test_injected_identity_source_survives_review_advance_and_reopen(self):
        source = generations()
        issued = set()

        def issue():
            value = next(source)
            issued.add(value)
            return value

        state = approved(pair(issue))
        for snapshot in (state, state.advance("schema", NEXT, [INTERNAL])):
            generation = member(snapshot, "schema").generation
            self.assertIn(generation, issued)
            reopened = snapshot.reopen_review("schema")
            fresh = member(reopened, "schema").generation
            self.assertIn(fresh, issued)
            self.assertNotEqual(fresh, generation)

    def test_transitions_are_silent_and_leave_no_files(self):
        out, err = StringIO(), StringIO()
        with TemporaryDirectory() as directory, chdir(directory):
            with redirect_stdout(out), redirect_stderr(err):
                state = approved(pair()).advance("schema", NEXT, [INTERNAL])
                pending = decide(state, "schema").reopen_review("client")
                with self.assertRaises(ValueError):
                    pending.reopen_review("missing")
                self.assertIs(pending.ready, False)
            self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
            self.assertEqual(list(Path.cwd().iterdir()), [])
