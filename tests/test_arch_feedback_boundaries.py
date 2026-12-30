"""Pin inclusive feedback limits and keep vote counts independent of weight."""

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import case, event


@pytest.mark.parametrize(
    "metric,minimum",
    [
        ("effective_n", 25),
        ("coverage_bps", 8000),
        ("support_bps", 9000),
    ],
)
@pytest.mark.parametrize(
    "offset,status,route,reason",
    [
        (0, "fixture-adequate", "known_confirmed", "fixture-model-calibrated"),
        (-1, "insufficient", "review_required", "insufficient-calibration"),
    ],
    ids=["at-minimum", "one-below"],
)
def test_calibration_minimum(metric, minimum, offset, status, route, reason):
    fixture = case()
    if metric == "support_bps":
        fixture["observations"][0]["prediction"][metric] = minimum + offset
    else:
        fixture["calibrations"][0][metric] = minimum + offset

    (row,) = evaluate(fixture)["rows"]
    assert row["calibration_status"] == status
    assert row["route"] == route
    assert row["reason"] == reason


def test_maximum_timestamp_is_accepted():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], at=2**53 - 1)]
    result = evaluate(fixture)
    assert result["quarantine"] == []
    assert result["summary"]["active_votes"] == 1


def test_timestamp_above_maximum_is_rejected():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], at=2**53)]
    with pytest.raises(ValueError):
        evaluate(fixture)


def test_duplicate_reviewer_repository_is_rejected():
    fixture = case()
    repos = fixture["reviewers"][0]["repos"]
    repos.append(repos[0])
    with pytest.raises(ValueError):
        evaluate(fixture)


def test_one_capped_vote_counts_once():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], evaluator="r1")]
    result = evaluate(fixture)
    (row,) = result["rows"]
    assert row["weighted_votes"] == {"confirmed": 5, "legitimate": 0, "uncertain": 0}
    assert result["summary"]["active_votes"] == 1
