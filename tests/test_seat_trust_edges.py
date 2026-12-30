"""Seat trust regression cases for S-chiron-116-1.

The local stdio server uses the wire examples in test_seat_trust.py to expose
outgoing trust writes and force refusals without touching a live profile.
"""
from __future__ import annotations

import json
import os
import shlex
import stat
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

from harness import seat_trust


@pytest.fixture
def lane(tmp_path: Path) -> Path:
    folder = tmp_path / "lane"
    (folder / ".codex").mkdir(parents=True)
    return folder.resolve()


def test_profile_update_preserves_mode_0640(tmp_path: Path, lane: Path) -> None:
    """Replacing the profile with a default private file would drop group read access."""
    profile = tmp_path / ".claude.json"
    profile.write_text("{}")
    profile.chmod(0o640)

    assert seat_trust.claude(lane, {"HOME": str(tmp_path)}) is True
    assert json.loads(profile.read_text())["projects"][str(lane)]["hasTrustDialogAccepted"] is True
    assert stat.S_IMODE(profile.stat().st_mode) == 0o640


def test_nested_config_refused_before_server_start(lane: Path) -> None:
    """A shallow scan would start the server with repository configuration present."""
    config = lane / ".codex" / "nested" / "config.toml"
    config.parent.mkdir()
    config.write_text('model = "example"\n')
    server = _server(lane)

    with pytest.raises(ValueError, match=r"config\.toml"):
        seat_trust.codex_launch_args(*server)
    assert not (lane.parent / "started").exists()


def test_persistent_trust_writes_only_new_project_hooks_and_returns_sorted_keys(lane: Path) -> None:
    """Path alone admits a user hook, and server order puts the last key first."""
    own = str(lane / ".codex/hooks.json")
    first, last = own + ":stop:0:0", own + ":stop:3:0"
    hooks = [
        _hook(own, last, "d"),
        _hook(own, own + ":stop:2:0", "c", status="trusted"),
        _hook(own, own + ":stop:1:0", "b", source="user"),
        _hook(own, first, "a"),
    ]

    keys = seat_trust.codex(*_server(lane, hooks))

    assert keys == [first, last]
    writes = [json.loads(line) for line in (lane.parent / "writes.jsonl").read_text().splitlines()]
    project_write, hook_write = writes
    assert project_write == {"keyPath": "projects", "mergeStrategy": "upsert",
                             "value": {str(lane): {"trust_level": "trusted"}}}
    assert hook_write == {
        "keyPath": "hooks",
        "mergeStrategy": "upsert",
        "value": {"state": {
            first: {"trusted_hash": "sha256:" + "a" * 64},
            last: {"trusted_hash": "sha256:" + "d" * 64},
        }},
    }


def test_launch_options_exclude_user_hook_at_project_path(lane: Path) -> None:
    """A matching path must neither grant user trust nor suppress the project hook."""
    own = str(lane / ".codex/hooks.json")
    project = own + ":stop:0:0"
    hooks = [_hook(own, project, "a"), _hook(own, own + ":stop:1:0", "b", source="user")]

    args = seat_trust.codex_launch_args(*_server(lane, hooks))

    assert args[::2] == ["-c", "-c"]
    options = tomllib.loads("\n".join(args[1::2]))
    assert options["projects"] == {str(lane): {"trust_level": "trusted"}}
    assert options["hooks"]["state"] == {project: {"trusted_hash": "sha256:" + "a" * 64}}
    assert not (lane.parent / "writes.jsonl").exists()


@pytest.mark.parametrize(("method", "destination"), [
    ("hooks/list", None),
    ("config/value/write", "projects"),
    ("config/value/write", "hooks"),
])
def test_server_refusal_identifies_failed_method(
        lane: Path, method: str, destination: str | None) -> None:
    """An ignored error or a generic failure would hide which operation was refused."""
    own = str(lane / ".codex/hooks.json")
    server = _server(lane, [_hook(own, own + ":stop:0:0", "a")], refuse=(method, destination))
    with pytest.raises(ValueError, match=f"refused {method}"):
        seat_trust.codex(*server)
    assert json.loads((lane.parent / "refused").read_text()) == [method, destination]
    if destination == "hooks":
        accepted = json.loads((lane.parent / "writes.jsonl").read_text())
        assert accepted["keyPath"] == "projects"


def _hook(path: str, key: str, digit: str, *, source: str = "project",
          status: str = "untrusted") -> dict[str, str]:
    return {"sourcePath": path, "key": key, "source": source, "trustStatus": status,
            "currentHash": "sha256:" + digit * 64}


def _server(lane: Path, hooks: list[dict[str, str]] | None = None,
            refuse: tuple[str, str | None] | None = None) -> tuple[str, Path, dict[str, str]]:
    home = lane.parent
    fake = home / "codex"
    script = home / "server.py"
    script.write_text(textwrap.dedent(f"""
        import json, sys
        from pathlib import Path

        home = Path(__file__).parent
        (home / "started").touch()
        listed = {{"data": [{{"cwd": ".", "hooks": {hooks or []!r}}}]}}
        for line in sys.stdin:
            request = json.loads(line)
            if "id" not in request:
                continue
            method = request["method"]
            reply = {{"id": request["id"]}}
            destination = request["params"]["keyPath"] if method == "config/value/write" else None
            if (method, destination) == {refuse!r}:
                (home / "refused").write_text(json.dumps([method, destination]))
                reply["error"] = {{"code": -32000, "message": "denied"}}
            else:
                if method == "config/value/write":
                    with (home / "writes.jsonl").open("a") as output:
                        print(json.dumps(request["params"]), file=output)
                reply["result"] = listed if method == "hooks/list" else {{"status": "ok"}}
            print(json.dumps(reply), flush=True)
        """))
    command = shlex.join([sys.executable, "-I", str(script)])
    fake.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    fake.chmod(0o700)
    return str(fake), lane, {"PATH": os.defpath, "HOME": str(home)}
