"""U-chiron-1007-1 regression and sequence tests at the composition boundary."""

from dataclasses import dataclass, replace
from random import Random

import pytest

from factory_core.evidence import EvidenceIntegrity
from factory_core.handover import DoneComposition, Handover, HandoverScope, compose_done
from factory_core.manifest import digest_obj
from tests.test_handover import _pass_verdict, _verb_map


@dataclass(frozen=True)
class Entry:
    lane: str = "a"
    position: int = 1
    verbs: tuple[str, ...] = ("brake",)
    proof: tuple[str, ...] = ("x",)
    event: str = ""

    def bind(self) -> Handover:
        record = Handover(
            self.lane, "coder", "withdraw" if self.event else "complete",
            HandoverScope(self.verbs), self.position, evidence_digests=self.proof,
            retracts=bool(self.event), forcing_event_digest=self.event,
        )
        body = record.authority_body()
        return replace(record, evidence=EvidenceIntegrity(body=body, claimed_digest=digest_obj(body)))


@pytest.fixture
def compose():
    def build(required):
        coverage = replace(_verb_map(), verb_ids=required)
        verdict = _pass_verdict(coverage)

        def run(*entries: Entry) -> DoneComposition:
            return compose_done(
                coverage, tuple(item.bind() for item in entries), verdict, validator="validator"
            )

        return run

    return build


@pytest.mark.parametrize("withdraw_first", [False, True])
def test_tied_withdrawal(compose, withdraw_first):
    """First-wins can mint a token or hide a conflict as ordinary missing coverage."""
    run = compose(("brake",))
    pair = (Entry(), Entry(verbs=(), event=digest_obj("changed")))
    result = run(*(pair[::-1] if withdraw_first else pair))
    assert not result.reachable and not result.token
    assert not result.covered_verbs and result.missing_verbs == ("brake",)
    assert any("conflict" in reason for reason in result.reasons)
    assert result == run(*pair) == run(*reversed(pair))


def test_split_and_final_change(compose):
    """Dropping the final lane or counting its stale completion changes the union."""
    run = compose(("brake", "turn"))
    last = Entry("b", verbs=("turn",))
    whole = run(Entry(verbs=("brake", "turn")))
    assert whole.reachable and whole.token == "__DONE__"
    assert run(Entry(), last) == whole == run(last, Entry(), last)
    changed = run(Entry(), replace(last, verbs=("brake",)))
    assert not changed.reachable and changed.missing_verbs == ("turn",)
    event = digest_obj("revision")
    withdraw = Entry("b", 2, (), event=event)
    result = run(Entry(), last, withdraw)
    assert result == run(withdraw, last, Entry())
    assert not result.reachable and result.covered_verbs == ("brake",)
    assert any(event in report for report in result.reports)


@pytest.mark.parametrize("left,right", [("x", "y"), ("x\ny", "x\nz"), ("x", "x\n")])
def test_final_evidence(compose, left, right):
    """Truncating evidence or accepting redundant coverage could hide a tied conflict."""
    run = compose(("brake",))
    a, b = (Entry(proof=("common", value)) for value in (left, right))
    backup = Entry("b")
    assert run(a, a) == run(a) and run(a).reachable
    result = run(a, backup, b, a)
    assert result == run(b, a, backup)
    assert result.covered_verbs == ("brake",) and not result.reachable and not result.token
    assert any("conflict" in reason for reason in result.reasons)
    newer = Entry(position=2)
    assert run(a, b, newer) == run(newer, b, a) == run(newer)
    assert run(newer).reachable


@dataclass(frozen=True)
class Expected:
    covered: set[str]
    conflicts: int
    withdrawals: set[str]


def expected_state(history: list[Entry]) -> Expected:
    """Highest position per lane, by exhaustive grouping of unique generated records."""
    covered: set[str] = set()
    withdrawals: set[str] = set()
    conflicts = 0
    for lane in {item.lane for item in history}:
        records = {item for item in history if item.lane == lane}
        highest = max(item.position for item in records)
        winners = [item for item in records if item.position == highest]
        if len(winners) > 1:
            conflicts += 1
        elif winners[0].event:
            withdrawals.add(winners[0].event)
        else:
            covered.update(winners[0].verbs)
    return Expected(covered, conflicts, withdrawals)


@pytest.mark.parametrize("seed", range(10))
def test_history(compose, seed):
    """A stale tie, replay clearing a conflict, or last-arrival winner breaks a prefix."""
    rng = Random(seed)
    required = ("brake", "turn")
    run = compose(required)
    history: list[Entry] = []
    for step in range(50):
        lane = rng.choice("abc")
        position = rng.randrange(1, 9)
        verbs = rng.choice(((), ("brake",), ("turn",), required))
        event = "" if verbs else digest_obj([lane, position])
        history.append(Entry(lane, position, verbs, event=event))
        expected = expected_state(history)
        result = run(*history)
        assert result == run(*reversed(history)), step
        missing = set(required) - expected.covered
        assert result.covered_verbs == tuple(sorted(expected.covered)), step
        assert result.missing_verbs == tuple(sorted(missing)), step
        assert sum("conflict" in r for r in result.reasons) == expected.conflicts, step
        assert len(result.reports) == len(expected.withdrawals), step
        for digest in expected.withdrawals:
            assert any(digest in r for r in result.reports), step
        allowed = not (missing or expected.conflicts)
        assert result.reachable == allowed, step
        assert result.token == ("__DONE__" if allowed else ""), step
