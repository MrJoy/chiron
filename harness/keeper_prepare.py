"""Pin the checked bytes before launch and keep acceptance outside the editable checkout."""

import hashlib
import os
import re
from collections.abc import Collection, Sequence
from pathlib import Path

from factory_runtime.host_git import run_host_git
from harness import keeper_settings as defaults
from harness.keeper_source import Refused, Task, read, save


def hold_path(root: Path) -> Path:
    return root.parent.parent / defaults.HOLDS / (root.name + ".json")


def hold_state(run_root: Path) -> str:
    path = hold_path(run_root)
    if run_root.parent.name != defaults.RUNS:
        return "none"
    try:
        state = read(path)["state"]
    except FileNotFoundError:
        return "none"
    if state not in ("held", "accepted"):
        raise ValueError("invalid keeper hold state")
    return state


def checked(task: Task, names: Collection[str]) -> dict[str, bytes]:
    if not task.approval or not (task.approval.get("by") or "").strip():
        raise Refused("no-approval")
    contents = {}
    missing = []
    for name in task.handover_order:
        path = task.handover_dir / name
        if Path(name).name != name or path.is_symlink() or not path.is_file():
            missing.append(name)
        else:
            contents[name] = path.read_bytes()
    spec = task.specification_file
    if (
        spec in contents
        and hashlib.sha256(contents[spec]).hexdigest() != task.specification_sha256.lower()
    ):
        raise Refused("specification-changed")
    if spec not in contents and spec not in missing:
        missing.append(spec)
    if missing:
        raise Refused("handover-incomplete", {"missing": missing})
    if (
        len(task.workstream) > defaults.MAX_WORKSTREAM_LENGTH
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", task.workstream)
        or task.workstream in names
    ):
        raise Refused("name-in-use")
    return contents


def reminder(folder: Path, order: Sequence[str]) -> str:
    return f"Read the handover again from {folder} in this order: " + ", ".join(order)


def _carry_origin(source: Path, clone: Path) -> None:
    """Read only local Git configuration. No transport or URL resolution is needed."""
    names = run_host_git(source, ["remote"]).splitlines()
    if b"origin" not in names:
        return
    url = run_host_git(source, ["config", "--local", "--null", "--get", "remote.origin.url"])
    if value := url.removesuffix(b"\0"):
        run_host_git(clone, ["config", "--local", "remote.origin.url", os.fsdecode(value)])


def prepare(home: Path, task: Task, contents: dict[str, bytes], branch: str) -> tuple[Path, Path]:
    name = task.workstream
    folder = home / defaults.HANDOVER / name
    repo = home / defaults.REPOS / name
    task_file = home / defaults.TASKS / name
    hold = hold_path(home / defaults.RUNS / name)
    for parent in (folder.parent, repo.parent, task_file.parent, hold.parent):
        parent.mkdir(mode=0o700, exist_ok=True)
    if not repo.exists():
        run_host_git(
            home,
            [
                "-c",
                "protocol.file.allow=always",
                "clone",
                "--local",
                "--no-hardlinks",
                "--",
                str(task.repo.resolve(strict=True)),
                str(repo),
            ],
        )
        run_host_git(repo, ["checkout", "-b", branch])
        _carry_origin(task.repo, repo)
    folder.mkdir(mode=0o700, exist_ok=True)
    for filename, data in contents.items():
        dest = folder / filename
        with dest.open("wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
    prompt = (
        reminder(folder, task.handover_order) + ". Repeat after every restart. "
        "Explain the job back as a question to the operator in your Validator inbox. "
        "The launcher blocks Coder and Tester lanes until the operator records acceptance. "
        "Wait for acceptance or a correction in your inbox. If the keeper asks what you "
        "are waiting on, reply in your own session. "
        f"{defaults.COMPLETION}\n\n"
    )
    task_file.write_bytes(prompt.encode() + b"\n\n".join(contents.values()))
    save(hold, {"state": "held"})
    return task_file, repo
