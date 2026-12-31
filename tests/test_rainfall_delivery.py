"""U-chiron-2689-1 regression tests. One ID must identify exactly one request.

Done (1) requires a FidelityError in either order. Its wording and the display
format of the affected IDs are not part of the contract.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from random import Random

import pytest

from factory_core.fidelity import Assessment, Attribution, Deliverable, FidelityError, render

EAST = "east/a.md"
WEST = "west/b.md"
REFS = frozenset({EAST, WEST})


def _requests(west_id: str) -> list[Deliverable]:
    return [Deliverable("g", EAST, "# Mist"), Deliverable(west_id, WEST, "# Pool")]


@pytest.mark.parametrize("reverse", [False, True], ids=["east-first", "west-first"])
@pytest.mark.parametrize("refs", [REFS, None], ids=["cited", "unchecked"])
def test_one_assessment_cannot_clear_two_requests(
    reverse: bool, refs: frozenset[str] | None
) -> None:
    """Even an unchecked citation must not hide an ambiguous enumeration."""
    requests = _requests("g")
    if reverse:
        requests.reverse()
    with pytest.raises(FidelityError):
        render(requests, [Assessment("g", "delivered")], [Attribution(EAST, "g")], refs)


@pytest.mark.parametrize("reverse", [False, True], ids=["west-first", "east-first"])
def test_duplicate_rows_take_precedence_over_missing_work(reverse: bool) -> None:
    """Even identical rows collide. W8 requires the error to identify affected IDs."""
    west = Deliverable("rain-west", WEST, "# Pool")
    east = Deliverable("rain-east", EAST, "# Mist")
    north = Deliverable("rain-north", "north/c.md", "# Frost")
    requests = [west, east, west, north, west, east]
    if reverse:
        requests.reverse()
    refs = frozenset(item.directive_ref for item in requests)
    with pytest.raises(FidelityError) as refused:
        render(requests, [], [], refs)
    assert east.deliverable_id in str(refused.value)
    assert west.deliverable_id in str(refused.value)


def test_distinct_requests_need_their_own_work_to_reach_done() -> None:
    """Changing just the west ID exposes the omission. Supplying both items clears it."""
    requests = _requests("b")
    assessments = [Assessment("g", "delivered")]
    work = [Attribution(EAST, "g")]
    missing = render(requests, assessments, work, REFS)
    assert missing.disposition == "scope-drift"
    assert missing.unserved == ("b",)
    assert missing.may_reach_done is False

    complete = render(
        requests,
        [*assessments, Assessment("b", "delivered")],
        [*work, Attribution(WEST, "b")],
        REFS,
    )
    assert complete.disposition == "delivers"
    assert complete.unserved == ()
    assert complete.shortfalls == ()
    assert complete.may_reach_done is True


@pytest.mark.parametrize("seed", range(10))
def test_repeated_reordered_and_fresh_reads_preserve_the_decision(seed: int) -> None:
    """Catch order-dependent collisions and decisions that leak between reads."""
    rng = Random(seed)
    scenarios = ["duplicate", "missing", "complete"] * 3 + ["duplicate-fully-attributed"]
    rng.shuffle(scenarios)
    # Ten journals, five reads each. Even attributing every path cannot make
    # a shared ID unambiguous.
    for scenario in scenarios:
        ids = [f"rain-{i}" for i in rng.sample(range(100), rng.randint(2, 9))]
        assessed = ids if scenario == "complete" else ids[:-1]
        duplicate = scenario in ("duplicate", "duplicate-fully-attributed")
        if duplicate:
            ids[-1] = rng.choice(assessed)

        requests = [Deliverable(key, f"{i}.md", f"# Cloud {i}") for i, key in enumerate(ids)]
        assessments = [Assessment(key, "delivered") for key in assessed]
        attributed = ids if scenario == "duplicate-fully-attributed" else assessed
        work = [Attribution(f"{i}.md", key) for i, key in enumerate(attributed)]
        refs = frozenset(item.directive_ref for item in requests)
        original = (requests, assessments, work, refs)
        reverse = (requests[::-1], assessments, work, refs)
        shuffled = (rng.sample(requests, len(requests)), assessments, work, refs)
        for inputs in (original, original, deepcopy(original), reverse, shuffled):
            if duplicate:
                with pytest.raises(FidelityError):
                    render(*inputs)
                continue
            result = render(*inputs)
            if scenario == "missing":
                assert result.disposition == "scope-drift"
                assert result.unserved == (ids[-1],)
                assert result.may_reach_done is False
            else:
                assert result.disposition == "delivers"
                assert result.unserved == ()
                assert result.may_reach_done is True


def _cli_inputs(command: str, west_id: str) -> dict[str, object]:
    return {
        "coverage": {
            "territories": [
                {
                    "territory_id": "rainfall",
                    "kind": "scenario",
                    "status": "covered",
                    "declared_by": "ratification",
                    "declaration_position": 10,
                }
            ],
            "adequacy": [],
            "verb_ids": ["record-rain"],
            "ratified_position": 1,
        },
        "promotion": {"allowed": True, "disposition": "pass" if command == "audit" else "promote"},
        "deliverables": [
            {"deliverable_id": "g", "directive_ref": EAST, "summary": "# Mist"},
            {"deliverable_id": west_id, "directive_ref": WEST, "summary": "# Pool"},
        ],
        "assessments": [{"deliverable_id": "g", "disposition": "delivered"}],
        "attributions": [{"artifact_ref": EAST, "deliverable_id": "g"}],
        "utterances": [
            {
                "utterance_id": ref,
                "speaker": "human",
                "position": i,
                "line_digest": "sha256:" + str(i) * 64,
            }
            for i, ref in enumerate((EAST, WEST), start=1)
        ],
    }


def _run_cli(argv: list[str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "HOME": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.mark.parametrize("command", ["verdict", "audit"])
def test_cli_refuses_duplicate_requests_without_publishing_output(
    tmp_path: Path, command: str
) -> None:
    """Neither command may turn ambiguous input into a report or a successful exit."""
    argv = [sys.executable, "-B", "-P", "-s", "-m", "factory_runtime.cli", command]
    if command == "audit":
        argv.extend(["--run-id", "rainfall"])
    argv.extend(
        [
            "--candidate",
            "sha256:" + "a" * 64,
            "--evaluated-position",
            "100",
            "--validator",
            "validator-seat",
        ]
    )
    inputs = {}
    for flag, payload in _cli_inputs(command, west_id="g").items():
        path = tmp_path / f"{flag}.json"
        inputs[path] = json.dumps(payload).encode()
        path.write_bytes(inputs[path])
        argv.extend([f"--{flag}", path.name])

    result = _run_cli(argv, tmp_path)
    assert result.returncode == 2, result
    assert result.stderr.strip()
    assert result.stdout == ""
    files = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert files == inputs

    # Rule out an unrelated input error by changing only the duplicate ID.
    distinct = _cli_inputs(command, west_id="b")["deliverables"]
    (tmp_path / "deliverables.json").write_text(json.dumps(distinct), encoding="utf-8")
    control = _run_cli(argv, tmp_path)
    assert control.returncode == 0, control
    report = json.loads(control.stdout)
    if command == "verdict":
        assert report["fidelity"]["disposition"] == "scope-drift"
        assert report["fidelity"]["unserved"] == ["b"]
    else:
        # As in test_audit, a blocked run earns no codes for defects on a pass.
        assert report["codes"] == []
