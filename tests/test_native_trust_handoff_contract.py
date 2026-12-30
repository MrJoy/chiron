"""S-chiron-482-1 requires a bound, reproducible, report-only handoff."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harness import native_trust_handoff, role_inputs, run_record


def git(repo, env, *args):
    subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, timeout=10
    )


@pytest.fixture
def prepared(tmp_path, fixture_coordinator_env):
    env = fixture_coordinator_env
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, env, "init", "-q")
    (repo / "spec.txt").write_text("sample input")
    git(repo, env, "add", "spec.txt")
    git(repo, env, "commit", "-qm", "sample")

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


def module_cli(runs, env, repeat=None):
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
        env=env,
        capture_output=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize("selector", ["--runs", "--role", "--agent", "--transport-observation"])
def test_module_rejects_even_identical_duplicate_selectors(
    prepared, fixture_coordinator_env, selector
):
    runs, _ = prepared
    result = module_cli(runs, fixture_coordinator_env, selector)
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


def tree_snapshot(root):
    entries = {}
    for path in (root, *root.rglob("*")):
        mode = path.lstat().st_mode
        payload = None
        if stat.S_ISLNK(mode):
            payload = os.readlink(path)
        elif stat.S_ISREG(mode):
            payload = path.read_bytes()
        entries[path.relative_to(root)] = (mode, payload)
    return entries


def assert_safety_warning(message):
    warning = " ".join(message.casefold().split())
    prohibition = r"\b(?:do not|don't|never|must not|avoid) "
    retry = r"retry(?:ing)? (?:a |the |any )?denied sockets?\b"
    change = r"(?:chang(?:e|ing)|modify(?:ing)?|alter(?:ing)?) (?:the )?trust settings\b"
    # One prohibition can govern both actions, or each can have its own.
    assert re.search(prohibition + rf"(?:{change},? (?:or|and) )?" + retry, warning), message
    assert re.search(prohibition + rf"(?:{retry},? (?:or|and) )?" + change, warning), message


def test_module_warns_with_final_newline_without_writes_or_authorization(
    prepared, tmp_path, fixture_coordinator_env
):
    runs, _ = prepared
    before = tree_snapshot(tmp_path)
    result = module_cli(runs, fixture_coordinator_env)
    assert result.returncode == 77, result.stderr
    assert result.stdout.endswith(b"\n")
    report = json.loads(result.stdout)
    assert report["status"] == "blocked"
    assert report["launchAuthorized"] is False
    assert report["nativeDecisionAuthorized"] is False
    assert report["transport"] == {"reported": "denied", "verified": False}
    assert_safety_warning(report["nextStep"])
    assert tree_snapshot(tmp_path) == before
