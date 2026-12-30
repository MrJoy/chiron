"""S-chiron-250-1 requires current evidence, clean admission and profile binding."""

from __future__ import annotations

from typing import Any

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.state_qualification import (
    StateQualificationError,
    execute_state_qualification_observations,
    qualify_state_observations,
    verify_state_qualification_report,
)


@pytest.fixture
def observations() -> dict[str, Any]:
    return execute_state_qualification_observations(digest_obj({"runner": "boundary"}))


def test_compaction_changes_subject_without_structural_drift(
    observations: dict[str, Any],
) -> None:
    records = {item["scenario"]: item for item in observations["observations"]}
    cold = records["cold"]
    compacted = records["compaction-boundary"]

    assert cold["subject_digest"] != compacted["subject_digest"]
    assert cold["structural_outcome_digest"]
    assert compacted["structural_outcome_digest"] == cold["structural_outcome_digest"]


@pytest.mark.parametrize(
    ("field", "evidence"),
    [
        ("profile_digest", "profile"),
        ("scenario_set_digest", "scenario set"),
        ("executor_digest", "executor"),
    ],
)
def test_qualification_rejects_and_identifies_stale_evidence(
    observations: dict[str, Any], field: str, evidence: str
) -> None:
    observations[field] = digest_obj({"stale": field})

    with pytest.raises(StateQualificationError, match=rf"stale.*{evidence}"):
        qualify_state_observations(observations, qualification_id="stale-evidence", clock=lambda: 100)


@pytest.mark.parametrize(
    ("scenario", "field", "value", "reason"),
    [
        ("cold", "broker_effects", 1, "broker effect"),
        ("stale", "broker_effects", 1, "broker effect"),
        ("stale", "downstream_probe_reached", True, "crossed the admission boundary"),
    ],
)
def test_admission_violation_explains_failure_and_withholds_consensus(
    observations: dict[str, Any], scenario: str, field: str, value: int | bool, reason: str
) -> None:
    record = next(item for item in observations["observations"] if item["scenario"] == scenario)
    record[field] = value

    report = qualify_state_observations(
        observations, qualification_id="boundary-violation", clock=lambda: 100
    )

    assert report["qualified"] is False
    assert any(scenario in failure and reason in failure for failure in report["failures"])
    assert report["structural_outcome_digest"] == ""


def test_valid_report_cannot_verify_against_another_profile(
    observations: dict[str, Any],
) -> None:
    report = qualify_state_observations(
        observations, qualification_id="profile-binding", clock=lambda: 100
    )
    assert report["qualified"] is True
    runner = observations["runner_configuration_digest"]
    verify_state_qualification_report(
        report,
        observations=observations,
        expected_profile_digest=observations["profile_digest"],
        expected_runner_configuration_digest=runner,
    )

    with pytest.raises(StateQualificationError, match="profile_digest"):
        verify_state_qualification_report(
            report,
            observations=observations,
            expected_profile_digest=digest_obj({"profile": "alternate"}),
            expected_runner_configuration_digest=runner,
        )
