"""Offline CLI receipt checks for an unsupported client."""

import json
import subprocess
import sys
from pathlib import Path


def run_unsupported_client():
    return subprocess.run(
        [sys.executable, "-m", "scripts.dash_qualification", "--client", "fixture-unknown"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def reject_nonfinite_number(token: str):
    raise ValueError(f"Invalid JSON number: {token}")


def test_stdout_is_one_json_receipt():
    receipt = json.loads(run_unsupported_client().stdout, parse_constant=reject_nonfinite_number)
    assert receipt["evidence"] == "unsupported"


def test_unsupported_client_exits_two():
    result = run_unsupported_client()
    assert result.returncode == 2
