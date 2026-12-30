"""S-chiron-482-1 requires a bound, reproducible, report-only handoff."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness import native_trust_handoff, role_inputs, run_record


def git(repo, *args):
    subprocess.run(
        ["git", *args], cwd=repo, env={"PATH": os.environ["PATH"]}, check=True, timeout=10
    )


@pytest.fixture
def prepared(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "spec.txt").write_text("sample input")
    git(repo, "add", "spec.txt")
    git(
        repo, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "sample",
    )

    runs = tmp_path / "runs"
    root = run_record.create(runs, "task", repo, b"Report only")
    role_inputs.prepare(runs, "task", "tester", tmp_path / "tester", ["spec.txt"], [])
    return runs, root / "inputs/tester.json"


def handoff(runs, agent="sample"):
    return native_trust_handoff.handoff(runs, "task", "tester", agent, "denied")


@pytest.mark.parametrize("field", ["role", "source_commit"])
def test_receipt_must_match_each_run_binding(prepared, field):
    runs, path = prepared
    receipt = json.loads(path.read_bytes())
    assert handoff(runs)["status"] == "blocked"
    receipt[field] = "coder" if field == "role" else "a" * 40
    path.write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="^invalid-role-input$"):
        handoff(runs)


def test_agent_limit_accepts_64_characters_and_refuses_65(prepared):
    runs, _ = prepared
    agent = "a" * 64
    report = handoff(runs, agent)
    assert report["agent"] == agent
    assert report["status"] == "blocked"
    with pytest.raises(ValueError, match="^invalid-handoff-request$"):
        handoff(runs, agent + "a")


def module_cli(runs, repeat=None):
    options = {
        "--runs": str(runs),
        "--role": "tester",
        "--agent": "sample",
        "--transport-observation": "denied",
    }
    args = [arg for pair in options.items() for arg in pair]
    if repeat:
        args.extend([repeat, options[repeat]])
    return subprocess.run(
        [sys.executable, "-B", "-m", "harness.native_trust_handoff", "task", *args],
        cwd=Path(__file__).resolve().parents[1],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize("selector", ["--runs", "--role", "--agent", "--transport-observation"])
def test_module_rejects_even_identical_duplicate_selectors(prepared, selector):
    runs, _ = prepared
    result = module_cli(runs, selector)
    assert result.returncode == 2
    assert result.stdout == b""
    assert result.stderr.strip() == b'{"error":"native-trust-handoff-unavailable"}'


def digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_both_digests_cover_sorted_compact_json_regardless_of_receipt_order(prepared):
    runs, path = prepared
    receipt = json.loads(path.read_bytes())
    expected_input = digest(receipt)
    digests = []
    for reverse in (False, True):
        ordered = dict(sorted(receipt.items(), reverse=reverse))
        path.write_text(json.dumps(ordered, indent=2))
        report = handoff(runs)
        assert report["inputReceiptDigest"] == expected_input
        claimed = report.pop("receiptDigest")
        assert claimed == digest(report)
        digests.append(claimed)
    assert digests[0] == digests[1]


def file_contents(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_module_warns_with_final_newline_without_writes_or_authorization(prepared, tmp_path):
    runs, _ = prepared
    before = file_contents(tmp_path)
    result = module_cli(runs)
    assert result.returncode == 77, result.stderr
    assert result.stdout.endswith(b"\n")
    report = json.loads(result.stdout)
    assert report["status"] == "blocked"
    assert report["launchAuthorized"] is False
    assert report["nativeDecisionAuthorized"] is False
    assert report["transport"] == {"reported": "denied", "verified": False}
    assert "do not retry a denied socket or change trust settings." in report["nextStep"]
    assert file_contents(tmp_path) == before
