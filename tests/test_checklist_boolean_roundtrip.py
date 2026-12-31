"""U-chiron-2716-1 regression. Only a boolean can carry an evidenced observation."""

import json
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path
from random import Random

import pytest

from factory_core.checklist import ChecklistItemResult, verify_checklist
from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj
from factory_runtime.promotion_gate import PROMOTION_VERDICT, PromotionGateError, render

ITEM = "reed/1"
SUBJECT = digest_obj({"candidate": "reed"})
FAILED = ("checklist-item-failed:reed/1",)


def _serialized(item_id: str, passed: bool, recorded_at: int = 1, detail: str = "") -> dict:
    # Bind the original observation independently of the checklist reader and verifier.
    body = {
        "checklist_item_id": item_id,
        "subject_digest": SUBJECT,
        "passed": passed,
        "recorded_at": recorded_at,
        "detail": detail,
    }
    digest = digest_obj(body)
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest)
    item = ChecklistItemResult(
        id=item_id, passed=passed, recorded_at=recorded_at, detail=detail, evidence=evidence
    )
    raw = json.loads(json.dumps(item.to_dict()))
    assert raw["passed"] is passed
    assert raw["evidence"] == {"body": body, "claimed_digest": digest}
    return raw


def _assert_rejected(raw: dict) -> None:
    try:
        result = ChecklistItemResult.from_dict(raw)
    except ValueError as error:
        assert str(error) == "checklist item 'passed' must be a boolean"
    else:
        report = verify_checklist((raw["id"],), (result,), SUBJECT)
        pytest.fail(f"Reader accepted malformed 'passed' and produced {report.to_dict()}")


def _read_boolean(raw: dict) -> ChecklistItemResult:
    expected = deepcopy(raw)
    item = ChecklistItemResult.from_dict(raw)
    assert item.passed is expected["passed"]
    encoded = item.to_dict()
    assert encoded["passed"] is expected["passed"]
    assert encoded["evidence"] == expected["evidence"]
    return item


def _assert_report(
    rows: Iterable[dict],
    *,
    required: tuple[str, ...] = (ITEM,),
    credit: tuple[str, ...] = (),
    failures: tuple[str, ...] = (),
    gaps: tuple[str, ...] = (),
    issues: tuple[str, ...] = (),
) -> None:
    items = [_read_boolean(row) for row in rows]
    report = verify_checklist(required, items, SUBJECT)
    # Each required item here occurs once. Exact lists catch both lost and doubled counts.
    satisfied = sorted(credit) == sorted(required)
    assert report.satisfied is satisfied
    assert sorted(report.required_item_ids) == sorted(required)
    assert sorted(report.satisfied_item_ids) == sorted(credit)
    assert report.failures == failures
    assert report.gaps == gaps
    assert report.integrity_issues == issues
    assert report.reports == ()

    displayed = json.loads(json.dumps(report.to_dict()))
    assert displayed["satisfied"] is satisfied
    assert sorted(displayed["required_item_ids"]) == sorted(required)
    assert sorted(displayed["satisfied_item_ids"]) == sorted(credit)
    assert displayed["failures"] == list(failures)
    assert displayed["gaps"] == list(gaps)
    assert displayed["integrity_issues"] == list(issues)
    assert displayed["reports"] == []


def test_textual_false_cannot_reuse_passing_evidence() -> None:
    """Changing only the outer flag must stop the read before it can credit reed/1."""
    original = _serialized(ITEM, True)
    changed = deepcopy(original)
    changed["passed"] = "false"
    _assert_report([original], credit=(ITEM,))
    _assert_rejected(changed)


@pytest.mark.parametrize(
    "value",
    [None, 0, 1, -1, 0.0, 1.0, "", "true", "False", "0", [], [False], {}, {"ok": True}],
    ids=json.dumps,
)
def test_other_non_boolean_values_are_rejected(value: object) -> None:
    """Accepting truthy containers or numbers equal to booleans would bypass the rule."""
    raw = _serialized(ITEM, True)
    raw["passed"] = value
    _assert_rejected(raw)


def test_missing_passed_cannot_default_to_an_observed_failure() -> None:
    raw = _serialized(ITEM, False)
    del raw["passed"]
    _assert_rejected(raw)


def test_missing_evidence_does_not_exempt_a_row_from_boolean_validation() -> None:
    raw = _serialized(ITEM, True)
    raw["evidence"] = None
    _assert_report([raw], gaps=("checklist-item-evidence-missing:reed/1",))
    raw["passed"] = "false"
    _assert_rejected(raw)


def test_absent_required_item_still_reports_one_gap() -> None:
    _assert_report([], gaps=("checklist-item-missing:reed/1",))


@pytest.mark.parametrize("passed", [True, False])
def test_boolean_round_trip_retains_the_observation_and_its_evidence(passed: bool) -> None:
    raw = _serialized(ITEM, passed)
    for source in (raw, raw, deepcopy(raw)):
        _assert_report(
            [source], credit=(ITEM,) if passed else (), failures=() if passed else FAILED
        )


@pytest.mark.parametrize("passed", [True, False])
def test_flipping_a_boolean_cannot_reuse_the_opposite_evidence(passed: bool) -> None:
    raw = _serialized(ITEM, not passed)
    raw["passed"] = passed
    _assert_report(
        [raw],
        failures=() if passed else FAILED,
        issues=("checklist-item-evidence-subject-mismatch:reed/1",),
    )


@pytest.mark.parametrize("seed", range(10))
def test_reordered_updates_preserve_independent_results(seed: int) -> None:
    """A second observation or a rejected copy cannot overwrite another item's credit."""
    rng = Random(seed)
    required = (ITEM, "reed/10")
    passing, failing = rng.sample(required, 2)
    originals = {
        passing: _serialized(passing, True, rng.randint(2, 100), "clear"),
        failing: _serialized(failing, False, rng.randint(101, 200), "pending"),
    }
    correction = _serialized(failing, True, rng.randint(201, 300), "clear")
    for order in (required, required[::-1]):
        staged = {}
        for item_id in order:
            staged[item_id] = deepcopy(originals[item_id])
            missing = tuple(
                f"checklist-item-missing:{key}" for key in required if key not in staged
            )
            _assert_report(
                staged.values(),
                required=required,
                credit=(passing,) if passing in staged else (),
                failures=(f"checklist-item-failed:{failing}",) if failing in staged else (),
                gaps=missing,
            )
        staged[failing] = deepcopy(correction)
        _assert_report(staged.values(), required=required, credit=required)

    changed = deepcopy(originals[passing])
    changed["passed"] = "false"
    for source in (changed, changed, deepcopy(changed)):
        _assert_rejected(source)
    _assert_report([originals[passing]], required=(passing,), credit=(passing,))


def test_promotion_gate_reports_malformed_input_without_writing_a_verdict(tmp_path: Path) -> None:
    """A parse refusal must not leave even a blocking verdict for a caller to consume."""
    valid = _serialized(ITEM, True)
    changed = deepcopy(valid)
    changed["passed"] = "false"
    control, malformed = tmp_path / "runs/control", tmp_path / "runs/malformed"
    for run, row in ((control, valid), (malformed, changed)):
        run.mkdir(parents=True)
        request = {"candidate_digest": SUBJECT, "gates": [row]}
        inputs = {"request": request, "policy": {}, "profile": {}}
        (run / "promotion_inputs.json").write_text(json.dumps(inputs), encoding="utf-8")

    # A readable request with no surfaces receives a normal blocking verdict.
    assert render(control)["allowed"] is False
    assert json.loads((control / PROMOTION_VERDICT).read_text(encoding="utf-8"))["allowed"] is False
    with pytest.raises(PromotionGateError, match="promotion-inputs-malformed"):
        render(malformed)
    assert not (malformed / PROMOTION_VERDICT).exists()
