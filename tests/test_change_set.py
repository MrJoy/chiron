"""C7 / T-F6. Exercise real snapshots and decisions through the caller API.

The brief gives operations but omits keyword spellings. Bind synthetic inputs
by public signature only. No failed operation is retried with different data.
"""

import sys
import unittest
from collections.abc import Mapping
from contextlib import chdir, redirect_stderr, redirect_stdout
from inspect import signature
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

# Safe-path unittest discovery adds tests/, but may omit the checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from harness.change_set import ChangeSet, Member
finally:
    sys.path.pop(0)

BASE = "a" * 40
CLIENT = "b" * 40
NEXT = "c" * 40
INTERFACE = "api/schema.json"
INTERNAL = "src/cache.py"


def arguments(operation, **facts):
    """Only supply fixture fields accepted by the public callable."""
    parameters = signature(operation).parameters
    return {key: value for key, value in facts.items() if key in parameters}


def member(name, head, dependencies=(), number=11):
    repo = f"fixture/{name}"
    paths = (INTERFACE,) if name == "service" else ()
    return Member(**arguments(
        Member, name=name, repo=repo, repository=repo, pr=number, number=number,
        pr_number=number, pull_request=number, head=head, sha=head, head_sha=head,
        commit=head, commit_sha=head, depends_on=dependencies, dependencies=dependencies,
        interface_paths=paths, interfaces=paths, ready=False,
    ))


def group(*members):
    create = getattr(ChangeSet, "create", ChangeSet)
    return create(**arguments(create, members=members, interface_paths=(INTERFACE,)))


def pair():
    return group(member("client", CLIENT, ("service",), 12), member("service", BASE))


def ordered(state):
    return state.members.values() if isinstance(state.members, Mapping) else state.members


def named(state, name):
    return next(item for item in ordered(state) if item.name == name)


def generation(state, name):
    item = named(state, name)
    return item.generation if hasattr(item, "generation") else state.generation


def review(state, name, head, decision, epoch=None):
    if epoch is None:
        epoch = generation(state, name)
    return state.record_review(**arguments(
        state.record_review, name=name, head=head, sha=head, head_sha=head,
        commit=head, commit_sha=head, reviewed_head=head, reviewed_sha=head,
        generation=epoch, ready=decision, approved=decision,
    ))


def approved():
    partial = review(pair(), "service", BASE, True)
    return review(partial, "client", CLIENT, True)


def advance(state, paths, head=NEXT, name="service"):
    return state.advance(**arguments(
        state.advance, name=name, head=head, sha=head, head_sha=head, commit=head,
        new_head=head, new_sha=head, new_head_sha=head, new_commit=head,
        changed_files=paths, changed_paths=paths, paths=paths,
    ))


class ChangeSetTests(unittest.TestCase):
    def test_dependency_precedes_client_and_both_decisions_count(self):
        initial = pair()
        self.assertEqual([m.name for m in ordered(initial)], ["service", "client"])
        self.assertFalse(initial.ready)
        for service in (False, True):
            partial = review(initial, "service", BASE, service)
            self.assertFalse(partial.ready)
            for client in (False, True):
                with self.subTest(service=service, client=client):
                    result = review(partial, "client", CLIENT, client)
                    self.assertIs(result.ready, service and client)
                    self.assertIs(named(result, "client").ready, client)
                    self.assertFalse(partial.ready)

    def test_reopening_revokes_approval_before_refusal(self):
        """C7 regression. A pending reassessment must immediately block the group."""
        before = approved()
        self.assertTrue(before.ready)
        old = generation(before, "client")
        pending = before.reopen_review("client")
        self.assertNotEqual(generation(pending, "client"), old)
        self.assertTrue(named(pending, "client").stale)
        self.assertFalse(named(pending, "client").ready)
        self.assertFalse(pending.ready)
        refused = review(pending, "client", CLIENT, False)
        self.assertFalse(named(refused, "client").ready)
        self.assertFalse(refused.ready)
        self.assertTrue(before.ready)
        self.assertFalse(named(before, "client").stale)
        self.assertEqual(generation(before, "client"), old)

    def test_refusal_can_be_replaced_without_moving_either_pin(self):
        """C7 regression. A refusal cannot permanently lock the current commit."""
        partial = review(pair(), "service", BASE, True)
        refused = review(partial, "client", CLIENT, False)
        self.assertFalse(refused.ready)
        pending = refused.reopen_review("client")
        self.assertTrue(named(pending, "client").stale)
        self.assertFalse(pending.ready)
        restored = review(pending, "client", CLIENT, True)
        self.assertTrue(restored.ready)
        self.assertTrue(named(restored, "client").ready)
        self.assertFalse(named(restored, "client").stale)
        self.assertFalse(refused.ready)

    def test_old_assessments_cannot_fill_later_rounds(self):
        current = approved()
        prior = []
        for decision in (False, True, False):
            prior.append(generation(current, "client"))
            pending = current.reopen_review("client")
            for old in prior:
                with self.assertRaises(ValueError):
                    review(pending, "client", CLIENT, True, old)
            self.assertFalse(pending.ready)
            current = review(pending, "client", CLIENT, decision)
            self.assertIs(current.ready, decision)

    def test_identical_retry_is_harmless_but_conflicting_retry_fails(self):
        for decision in (False, True):
            with self.subTest(decision=decision):
                pending = approved().reopen_review("client")
                epoch = generation(pending, "client")
                result = review(pending, "client", CLIENT, decision, epoch)
                retry = review(result, "client", CLIENT, decision, epoch)
                self.assertIs(retry.ready, decision)
                self.assertEqual(generation(retry, "client"), epoch)
                with self.assertRaises(ValueError):
                    review(retry, "client", CLIENT, not decision, epoch)
                self.assertIs(retry.ready, decision)

    def test_interface_change_in_single_use_paths_invalidates_peer(self):
        """C7 regression. Consuming paths in validation must not hide the schema."""
        for paths in ((INTERFACE,), (INTERNAL, INTERFACE), (INTERFACE, INTERNAL)):
            with self.subTest(paths=paths):
                before = approved()
                old = generation(before, "client")
                moved = advance(before, iter(paths))
                self.assertFalse(moved.ready)
                self.assertTrue(named(moved, "client").stale)
                self.assertNotEqual(generation(moved, "client"), old)
                partial = review(moved, "service", NEXT, True)
                self.assertFalse(partial.ready)
                with self.assertRaises(ValueError):
                    review(partial, "client", CLIENT, True, old)
                restored = review(partial, "client", CLIENT, True)
                self.assertTrue(restored.ready)
                self.assertFalse(named(restored, "client").stale)
                self.assertTrue(before.ready)
                self.assertFalse(named(before, "client").stale)

    def test_replacement_changes_which_paths_invalidate_reviews(self):
        moved = approved().advance("service", NEXT, [], interfaces={"service": (INTERNAL,)})
        self.assertTrue(named(moved, "client").stale)
        current = review(review(moved, "service", NEXT, True), "client", CLIENT, True)
        self.assertTrue(current.ready)
        old_path = advance(current, [INTERFACE], BASE)
        self.assertFalse(named(old_path, "client").stale)
        new_path = advance(current, [INTERNAL], BASE)
        self.assertTrue(named(new_path, "client").stale)

    def test_foreign_declaration_is_rejected_before_reading_diff(self):
        current = approved()
        paths = iter([INTERFACE])
        with self.assertRaises(ValueError):
            current.advance("service", NEXT, paths, interfaces={"client": (INTERNAL,)})
        self.assertEqual(list(paths), [INTERFACE])
        self.assertTrue(current.ready)

    def test_reused_diff_cannot_be_treated_as_a_known_empty_diff(self):
        current = approved()
        paths = iter([INTERFACE])
        self.assertTrue(named(advance(current, paths), "client").stale)
        with self.assertRaises(ValueError):
            advance(current, paths)
        self.assertFalse(named(advance(current, []), "client").stale)

    def test_internal_change_requires_only_the_moved_pin_to_be_reviewed(self):
        moved = advance(approved(), iter((INTERNAL,)))
        self.assertFalse(moved.ready)
        self.assertFalse(named(moved, "client").stale)
        with self.assertRaises(ValueError):
            review(moved, "service", BASE, True)
        self.assertTrue(review(moved, "service", NEXT, True).ready)

    def test_wrong_commit_cannot_approve_an_unreviewed_member(self):
        partial = review(pair(), "service", BASE, True)
        with self.assertRaises(ValueError):
            review(partial, "client", BASE, True)
        self.assertFalse(partial.ready)
        self.assertTrue(review(partial, "client", CLIENT, True).ready)

    def test_unknown_member_cannot_update_a_snapshot(self):
        current = approved()
        with self.assertRaises(ValueError):
            current.reopen_review("absent")
        with self.assertRaises(ValueError):
            advance(current, (INTERNAL,), name="absent")
        with self.assertRaises(ValueError):
            review(current, "absent", CLIENT, True, generation(current, "client"))
        self.assertTrue(current.ready)

    def test_invalid_pin_cannot_enter_or_replace_a_member(self):
        current = approved()
        for pin in ("", "z" * 40, "branch"):
            with self.subTest(pin=pin):
                with self.assertRaises(ValueError):
                    group(member("service", pin), member("client", CLIENT, ("service",), 12))
                with self.assertRaises(ValueError):
                    advance(current, (INTERNAL,), pin)
                self.assertTrue(current.ready)

    def test_late_invalid_path_is_rejected_even_after_an_interface_match(self):
        current = approved()
        for path in ("", "../outside", "/absolute", "api/../escape"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                advance(current, iter((INTERFACE, path)))
        self.assertTrue(current.ready)

    def test_missing_self_and_cyclic_dependencies_are_rejected(self):
        for deps in (("absent",), ("service",), ("client",)):
            with self.subTest(dependencies=deps), self.assertRaises(ValueError):
                group(member("service", BASE, deps), member("client", CLIENT, ("service",), 12))

    def test_duplicate_names_cannot_hide_a_pin(self):
        with self.assertRaises(ValueError):
            group(member("service", BASE), member("service", CLIENT, number=12))

    def test_caller_cannot_overwrite_snapshot_or_member(self):
        current = approved()
        with self.assertRaises((AttributeError, TypeError)):
            current.members = ()
        with self.assertRaises((AttributeError, TypeError)):
            named(current, "client").ready = False
        self.assertTrue(current.ready)

    def test_success_and_validation_failure_leave_no_output_or_files(self):
        out, err = StringIO(), StringIO()
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            pending = approved().reopen_review("client")
            self.assertTrue(review(pending, "client", CLIENT, True).ready)
            with self.assertRaises(ValueError):
                advance(pending, ("../outside",))
            self.assertEqual(list(Path.cwd().iterdir()), [])
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
