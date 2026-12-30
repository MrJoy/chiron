"""S-chiron-126-1 requires lane execution to preserve argv, status and the granted environment."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parents[1] / "harness" / "lane_env.sh"
ARGS = ("first", "", "two words", "last")
PROBE = """\
import json
import os
import sys

print(json.dumps({
    "args": sys.argv[1:],
    "home": os.getenv("HOME"),
    "term": os.getenv("TERM"),
    "lang": os.getenv("LANG"),
    "token": os.getenv("LANE_TOKEN"),
}))
"""


def test_lane_preserves_argument_boundaries_and_exit_37(tmp_path: Path) -> None:
    """Dropping or splitting arguments or mapping a child failure to 127 must fail."""
    result = run_lane(tmp_path, term="probe-terminal", status=37)

    assert result.returncode == 37, result.stderr
    report = json.loads(result.stdout)
    assert report["args"] == list(ARGS)
    assert report["home"] == str(tmp_path)
    assert report["term"] == "probe-terminal"
    assert report["lang"] == "C.UTF-8"
    assert report["token"] == "sample-value"


# Bash can set an absent TERM to dumb itself. An empty TERM also exercises the fallback.
@pytest.mark.parametrize("term", [None, ""], ids=["absent", "empty"])
def test_blank_lines_allow_grant_and_term_defaults_to_dumb(tmp_path: Path, term: str | None) -> None:
    """Rejecting blanks, losing the grant or omitting the terminal fallback must fail."""
    result = run_lane(tmp_path, term=term, status=0)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["token"] == "sample-value"
    assert report["term"] == "dumb"
    assert report["home"] == str(tmp_path)
    assert report["lang"] == "C.UTF-8"
    assert report["args"] == list(ARGS)


def run_lane(tmp_path: Path, *, term: str | None, status: int) -> subprocess.CompletedProcess[str]:
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "LANE_TOKEN").write_text("sample-value")
    (tmp_path / "manifest").write_text("\n# test grant\n\nLANE_TOKEN\n\n")
    (tmp_path / "probe.py").write_text(PROBE + f"sys.exit({status})\n")
    env = {"PATH": "/usr/bin:/bin", "HARNESS_SECRETS": str(secrets)}
    env["FACTORY_PYTHON"] = sys.executable
    if term is not None:
        env["TERM"] = term
    return subprocess.run(
        ["bash", str(WRAPPER), "manifest", "--", sys.executable, "-I", "probe.py", *ARGS],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
