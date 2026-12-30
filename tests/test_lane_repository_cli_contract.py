"""S-chiron-209-1 requires CLI receipts to describe the actual lane and frozen files."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime.snapshot import verify_frozen_tree

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def lane(tmp_path: Path) -> Path:
    source = tmp_path / "lane"
    subprocess.run(
        ["git", "init", "-q", str(source)],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"},
        check=True,
        timeout=15,
    )
    (source / "note.txt").write_bytes(b"blue\n")
    (source / "data.bin").write_bytes(b"\x00\xff\x01")
    (source / "draft.txt").write_bytes(b"omit me\n")
    return source


def run_cli(lane: Path, command: str, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "harness.lane_repository",
            command,
            "--source",
            str(lane),
            *options,
        ],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "HOME": str(lane.parent)},
        capture_output=True,
        text=True,
        timeout=15,
    )


def freeze(lane: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return run_cli(
        lane,
        "freeze",
        "--store",
        str(lane.parent / "snapshots"),
        "--durable-through",
        str(lane.parent),
        *options,
    )


def test_freeze_refuses_manifest_digest_without_control_root(lane: Path) -> None:
    """A partial binding must neither produce a receipt nor fail for an unrelated reason."""
    result = freeze(lane, "--target-manifest-digest", "sha256:" + "a" * 64)

    assert result.returncode == 70, result.stderr
    assert result.stdout == ""
    assert "--control-root and --target-manifest-digest must be given together" in result.stderr


def test_freeze_reports_only_the_projected_files(lane: Path) -> None:
    """Catch excluded bytes leaking into the snapshot or counts and misleading handoff JSON."""
    config = lane.parent / "projection.conf"
    config.write_text("freeze-exclude: draft.txt\n", encoding="utf-8")

    result = freeze(lane, "--projection-conf", str(config))

    assert result.returncode == 0, result.stderr
    export = json.loads(result.stdout)
    files = Path(export["files_directory"])
    assert {entry.name for entry in files.iterdir()} == {"note.txt", "data.bin"}
    assert (files / "note.txt").read_bytes() == b"blue\n"
    assert (files / "data.bin").read_bytes() == b"\x00\xff\x01"
    # The manifest preserves source modes even when the published files are read-only.
    digest = export["tree_digest"]
    assert digest
    snapshot = verify_frozen_tree(files.parent, expected_digest=digest)
    assert snapshot.digest == digest
    assert snapshot.files_directory == files
    assert export["source_file_count"] == 2
    assert export["source_bytes"] == 5 + 3
    assert export["git_invoked_after_handoff"] is False


def test_validate_declares_agent_ownership_after_launch(lane: Path) -> None:
    """Validation must not imply that the host can keep using Git after launch."""
    result = run_cli(lane, "validate")

    assert result.returncode == 0, result.stderr
    validation = json.loads(result.stdout)
    assert validation["ownership_after_launch"] == "agent-owned-radioactive-no-host-git"
