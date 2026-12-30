"""Offline CLI receipt checks for an unsupported client."""

import json
import subprocess
import sys


def run_unsupported_client():
    return subprocess.run(
        [sys.executable, "-m", "scripts.dash_qualification", "--client", "fixture-unknown"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def test_stdout_is_one_json_receipt():
    receipt = json.loads(run_unsupported_client().stdout)
    assert receipt["evidence"] == "unsupported"


def test_unsupported_client_exits_two():
    result = run_unsupported_client()
    assert result.returncode == 2
