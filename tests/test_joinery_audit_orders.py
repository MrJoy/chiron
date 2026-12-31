"""R-chiron-364-1: only non-empty string digests identify audit vocabularies."""

import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.audit import AuditError, frequency_table

Row = dict[str, object]


def row(run: str, digest: str, code: str = "uncoded-pass") -> Row:
    return {"run_id": run, "code": code, "count": 1, "vocab_digest": digest}


@pytest.mark.parametrize("fields", [
    {"vocab_digest": None},
    {"vocab_digest": 7},
    {"vocab_digest": ""},
    {},
])
def test_bad_digest_refuses_whole_table(tmp_path: Path, fields: Row) -> None:
    invalid: Row = {"run_id": "rail", "code": "uncoded-pass", "count": 1, **fields}
    rows = [row("first", "a"), invalid]
    with pytest.raises(AuditError, match="malformed row"):
        frequency_table(rows)

    source = tmp_path / "rows.json"
    source.write_text(json.dumps(rows), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "factory_runtime.cli", "audit-table", "--rows", str(source)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 1
    assert "audit-table: refusing to count a malformed row" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("seed", range(10))
def test_order_and_descriptions_preserve_hand_tally(seed: int) -> None:
    rows = [
        row("rail", "b"),
        row("rail", "a"),
        row("rail", "a"),
        row("rail", "a", "verdict-overclaim"),
        row("road", "a"),
    ]
    rows[1]["description"] = ""
    rows[2]["description"] = "x" * 8192
    random.Random(seed).shuffle(rows)
    assert frequency_table(rows) == (
        {
            "vocab_digest": "a",
            "code": "verdict-overclaim",
            "firings": 1,
            "runs_observed": 2,
            "label": "verdict-overclaim — 1 firings across 2 runs",
        },
        {
            "vocab_digest": "a",
            "code": "uncoded-pass",
            "firings": 2,
            "runs_observed": 2,
            "label": "uncoded-pass — 2 firings across 2 runs",
        },
        {
            "vocab_digest": "b",
            "code": "uncoded-pass",
            "firings": 1,
            "runs_observed": 1,
            "label": "uncoded-pass — 1 firings across 1 runs",
        },
    )
