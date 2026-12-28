"""Shared scripted world for the keeper tests.

Invariant: these helpers only set conditions (what each run looks like, what time it is, how
much disk is free, whether the work source answers) and record the keeper's outward acts on a
run. No expected value comes from here: every expectation in the keeper tests is derived from
the keeper's public contract, and the evidence is what the keeper then does at the real file
work source, in its event log, in its listing and on disk.

What is real and what is a double:

* real: ``harness.keeper.Keeper``, ``FileSource``, ``hold_state``, the file system, git;
* double: ``ScriptedDriver`` stands in for the run driver (no agent, no terminal multiplexer),
  ``Clock`` for time, a plain number for free disk space, ``SwitchableSource`` to make the
  real file source unreachable. Each is passed in at a declared seam; nothing is patched.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from harness.keeper import (
    FileSource,
    Keeper,
    Observation,
    Refused,
    SourceUnavailable,
    StartBlocked,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TASKS_SCHEMA = "factory-keeper-tasks/1"
EVENT_SCHEMA = "factory-keeper-event/1"
ORDER = ("1-conversation.md", "2-spec.md", "0-read-me-first.md")
SPECIFICATION = "2-spec.md"
APPROVAL = {"by": "owner", "at": "2026-12-28T20:48:00Z", "source": "said in the planning talk"}
NO_KEY = object()
PROBE = "probe-host:probe"
GIB = 2**30
EVENT_KINDS = frozenset({
    "keeper-started", "keeper-stopped", "start", "start-refused", "accepted", "question",
    "restart", "parked", "unparked", "limit", "finished", "failure", "claim-lost", "stop",
    "paused", "unpaused", "say", "sign-in-needed", "disk-low", "source-unreachable",
})
LIVE_STATES = frozenset({"held", "working", "quiet", "waiting", "parked", "limit", "dead"})
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_TEMPORARY_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")


def iso(moment: datetime) -> str:
    """The event timestamp form the contract shows: whole seconds, UTC, a trailing Z."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_temporary(path: Path) -> bool:
    """Whether a path sits in one of the folders the contract calls temporary."""
    real = str(path.resolve())
    roots = [*_TEMPORARY_ROOTS]
    if os.environ.get("TMPDIR"):
        roots.append(str(Path(os.environ["TMPDIR"]).resolve()))
    return any(real == root or real.startswith(root.rstrip("/") + "/") for root in roots)


class Clock:
    """An injected clock: time moves only when a test says so."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 28, 21, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


@dataclass
class RunScript:
    """What one run looks like from outside; a test edits this to set a condition."""

    alive: bool = True
    final: bool = False
    progress: str = "p0"
    question: str | None = None
    usage_limit: bool = False


@dataclass(frozen=True)
class StartCall:
    """One start the keeper asked for, with the task text as it stood at that moment."""

    name: str
    task_file: Path
    repo: Path
    task_text: str


class ScriptedDriver:
    """Run-driver double: scripted observations in, the keeper's acts on runs out.

    Like the real driver it makes the run root under ``HOME/runs/NAME`` when a run starts. A
    started or resumed run is alive until a test (or a stop) says otherwise.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.runs: dict[str, RunScript] = {}
        self.started: list[StartCall] = []
        self.resumed: list[str] = []
        self.delivered: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.foreign_count = 0
        self.sign_in_needed = False
        self.validator_unsupported = False
        self.start_attempts: list[str] = []
        self.unobservable: set[str] = set()

    # -- the declared seam ------------------------------------------------------------------
    def start(self, name: str, *, task_file: Path, repo: Path) -> None:
        self.start_attempts.append(name)
        if self.validator_unsupported:
            raise StartBlocked("validator-unsupported")
        if self.sign_in_needed:
            raise StartBlocked("sign-in")
        text = Path(task_file).read_text(encoding="utf-8")
        (self.home / "runs" / name).mkdir(parents=True, exist_ok=True)
        self.started.append(StartCall(name, Path(task_file), Path(repo), text))
        self.runs[name] = RunScript()

    def resume(self, name: str) -> None:
        if self.sign_in_needed:
            raise StartBlocked("sign-in")
        self.resumed.append(name)
        if name in self.runs:
            self.runs[name].alive = True

    def observe(self, name: str) -> Observation:
        if name in self.unobservable:
            raise RuntimeError(f"cannot read run {name}")
        script = self.runs.get(name, RunScript(alive=False, progress=""))
        return Observation(
            alive=script.alive, final=script.final, progress=script.progress,
            question=script.question, usage_limit=script.usage_limit,
        )

    def deliver(self, name: str, text: str) -> None:
        self.delivered.append((name, text))

    def stop(self, name: str) -> None:
        self.stopped.append(name)
        if name in self.runs:
            self.runs[name].alive = False

    def foreign(self) -> int:
        return self.foreign_count

    # -- conditions and readings for tests --------------------------------------------------
    def started_names(self) -> list[str]:
        return [call.name for call in self.started]

    def messages_for(self, name: str) -> list[str]:
        return [text for target, text in self.delivered if target == name]

    def kill(self, name: str) -> None:
        """The run's Validator process is gone and the run was not closed on purpose."""
        self.runs[name].alive = False

    def finish(self, name: str) -> None:
        """The run closed on purpose (or its checks are green) and its process ended."""
        self.runs[name].alive = False
        self.runs[name].final = True

    def progress(self, name: str) -> None:
        """A commit, a message or a test result appeared in the run."""
        script = self.runs[name]
        script.progress = f"{script.progress}+"


class SwitchableSource:
    """The real file work source behind a switch that makes it unreachable."""

    def __init__(self, inner: FileSource) -> None:
        self.inner = inner
        self.reachable = True

    def _gate(self) -> None:
        if not self.reachable:
            raise SourceUnavailable("the work source is switched off")

    def ready(self) -> list[Any]:
        self._gate()
        return self.inner.ready()

    def claim(self, task_id: str, worker: str, *, branch: str, lease_seconds: int) -> None:
        self._gate()
        self.inner.claim(task_id, worker, branch=branch, lease_seconds=lease_seconds)

    def beat(self, task_id: str, worker: str, *, note: str, waiting: bool = False) -> None:
        self._gate()
        self.inner.beat(task_id, worker, note=note, waiting=waiting)

    def release(self, task_id: str, worker: str, *, note: str, branch: str) -> None:
        self._gate()
        self.inner.release(task_id, worker, note=note, branch=branch)

    def done(self, task_id: str, worker: str, *, evidence: str) -> None:
        self._gate()
        self.inner.done(task_id, worker, evidence=evidence)


class OvertakenSource(SwitchableSource):
    """The real file work source, with another worker that wins a race for named tasks.

    Each time the keeper is offered the ready tasks, the other worker claims the named ones
    through its own real source before the keeper can. The offer the keeper holds is
    honest but already stale, which is the moment between being offered a task and
    claiming it; the refusal the keeper then meets is the real source's own."""

    def __init__(self, inner: FileSource, rival: FileSource, *, worker: str,
                 tasks: tuple[str, ...]) -> None:
        super().__init__(inner)
        self.rival = rival
        self.worker = worker
        self.tasks = tasks
        self.offered: list[list[str]] = []

    def ready(self) -> list[Any]:
        offer = super().ready()
        self.offered.append([task.id for task in offer])
        for task in offer:
            if task.id in self.tasks:
                self.rival.claim(task.id, self.worker, branch=f"keeper/{task.workstream}",
                                 lease_seconds=10**6)
        return offer


def git(repo: Path, *args: str) -> str:
    """Run real git in a scratch repository and return its trimmed output."""
    result = subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, timeout=60,
    )
    return result.stdout.strip()


def make_repository(path: Path) -> Path:
    """A scratch repository with one commit on ``main``."""
    path.mkdir(parents=True)
    git(path, "init", "--quiet", "--initial-branch=main")
    (path / "README.md").write_text("scratch repository\n", encoding="utf-8")
    (path / "app.py").write_text("print('scratch')\n", encoding="utf-8")
    git(path, "add", "README.md", "app.py")
    git(path, "commit", "--quiet", "-m", "first commit")
    return path


def handover_files(label: str) -> dict[str, str]:
    """Distinct handover texts per build, with the awkward bytes a careless copy would lose."""
    return {
        "1-conversation.md": (
            f"# Conversation about {label}\n\n"
            f"Owner: an empty basket for {label} is allowed and totals zero.\n"
            "  an indented line\twith a tab and trailing spaces  \n\n"
            f"```sh\necho \"{label}\" && true\n```\n"
            "Umlaut \u00fc, \u65e5\u672c\u8a9e and an em dash \u2014 all kept.\n"
        ),
        "2-spec.md": (
            f"# Specification for {label}\n\n"
            f"1. Build the {label} total.\n2. Stop at a pull request.\n"
        ),
        "0-read-me-first.md": f"Read me first ({label}).\nThis file has no final newline",
    }


def make_handover(directory: Path, label: str) -> Path:
    """A handover folder as an owner would leave it: ordinary, world-readable modes."""
    directory.mkdir(parents=True)
    directory.chmod(0o755)
    for name, text in handover_files(label).items():
        target = directory / name
        target.write_bytes(text.encode("utf-8"))
        target.chmod(0o644)
    return directory


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_events(home: Path, kind: str | None = None) -> list[dict[str, Any]]:
    """Every event in the keeper's log, one JSON object per line, optionally of one kind."""
    log = home / "events.jsonl"
    if not log.exists():
        return []
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return [event for event in events if kind is None or event["kind"] == kind]


class World:
    """One keeper home, its scripted runs, a shared tasks file, a clock and a scratch repo."""

    def __init__(self, root: Path, *, worker: str = "host-a:keeper") -> None:
        self.root = root
        self.home = root / "keeper-home"
        self.worker = worker
        self.tasks_path = root / "work" / "tasks.json"
        self.repo = make_repository(root / "origin")
        self.clock = Clock()
        self.driver = ScriptedDriver(self.home)
        self.free_bytes = 100 * GIB
        self.entries: list[dict[str, Any]] = []
        self.tasks_path.parent.mkdir(parents=True)
        self.write_tasks()

    def sibling(self, name: str, worker: str) -> World:
        """A second keeper site (own home and runs) on the same tasks file and clock."""
        other = copy.copy(self)
        other.home = self.root / name
        other.worker = worker
        other.driver = ScriptedDriver(other.home)
        return other

    # -- the approved-tasks file ------------------------------------------------------------
    def add_task(self, task_id: str, workstream: str, *, after: tuple[str, ...] = (),
                 approval: Any = APPROVAL) -> dict[str, Any]:
        handover = make_handover(self.root / "handover-sources" / task_id, workstream)
        entry: dict[str, Any] = {
            "id": task_id, "workstream": workstream, "title": f"Build {workstream}",
            "repo": str(self.repo), "goal": "g1", "after": list(after),
            "specification": {"file": SPECIFICATION,
                              "sha256": sha256_file(handover / SPECIFICATION)},
            "handover": {"dir": str(handover), "order": list(ORDER)},
        }
        if approval is not NO_KEY:
            entry["approval"] = approval
        self.entries.append(entry)
        self.write_tasks()
        return entry

    def write_tasks(self) -> None:
        document = {"schema": TASKS_SCHEMA, "tasks": self.entries}
        self.tasks_path.write_text(json.dumps(document, indent=1), encoding="utf-8")

    def handover_source(self, task_id: str) -> Path:
        return self.root / "handover-sources" / task_id

    # -- the work source, seen by this keeper and by other workers ---------------------------
    def source(self) -> FileSource:
        return FileSource(self.tasks_path, clock=self.clock)

    def ready_ids(self) -> list[str]:
        return [task.id for task in self.source().ready()]

    def holder(self, task_id: str) -> str | None:
        """Who holds a task, asked the way another worker would find out: by claiming it."""
        probe = self.source()
        try:
            probe.claim(task_id, PROBE, branch="probe", lease_seconds=1)
        except Refused as refusal:
            if refusal.reason == "held-by":
                return refusal.detail["holder"]
            return f"<{refusal.reason}>"
        probe.release(task_id, PROBE, note="probe only", branch="probe")
        return None

    # -- the keeper under test ---------------------------------------------------------------
    def keeper(self, *, source: Any = None, **settings: Any) -> Keeper:
        settings.setdefault("allow_temporary_home", True)
        return Keeper(
            self.home, source if source is not None else self.source(), self.driver,
            worker=self.worker, clock=self.clock,
            disk_free=lambda _path: self.free_bytes, **settings,
        )

    def pass_time(self, keeper: Keeper, seconds: int, *, step: int = 100) -> None:
        """Let time go by in steps shorter than a sleep gap, with one keeper pass per step."""
        elapsed = 0
        while elapsed < seconds:
            self.clock.advance(min(step, seconds - elapsed))
            elapsed += step
            keeper.tick()

    def events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return read_events(self.home, kind)

    def run(self, keeper: Keeper, workstream: str) -> dict[str, Any]:
        """One workstream's entry in the keeper's listing."""
        matches = [run for run in keeper.list()["runs"] if run["workstream"] == workstream]
        assert len(matches) == 1, f"expected one listed run named {workstream}: {matches}"
        return matches[0]

    def states(self, keeper: Keeper) -> dict[str, str]:
        return {run["workstream"]: run["state"] for run in keeper.list()["runs"]}

    def start_working(self, keeper: Keeper, *workstreams: str) -> None:
        """One pass to start what is ready, then accept the named builds so they work."""
        keeper.tick()
        for name in workstreams:
            keeper.accept(name, by="owner", source="explained back in the planning talk")
        keeper.tick()


def child_environment(base: dict[str, str]) -> dict[str, str]:
    """A child process environment that imports the same code this test process imported.

    Only the import path is added to the declared fixture environment; nothing ambient."""
    return {**base, "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry)}


def _remove(path: Path) -> None:
    path.unlink()


def _write(text: str):
    def damage(path: Path) -> None:
        path.write_text(text, encoding="utf-8")
    return damage


# Each way the approved-tasks file can stop being readable, with the cause the keeper reports.
BROKEN_TASK_FILES = {
    "missing": (_remove, "missing-file"),
    "not-json": (_write('{"schema": "factory-keeper-tasks/1", "tasks": [oops'), "invalid-file"),
    "wrong-schema": (_write(json.dumps({"schema": "factory-keeper-tasks/9", "tasks": []})),
                     "invalid-file"),
    "wrong-shape": (_write(json.dumps({"schema": TASKS_SCHEMA, "tasks": {"t1": "alpha"}})),
                    "invalid-file"),
}


def keeper_command(*args: str) -> list[str]:
    """The ``factory keeper`` command line through the package's declared entry point."""
    boot = ("import sys; from factory_runtime.cli import main; "
            "sys.argv[0] = 'factory'; raise SystemExit(main())")
    return [sys.executable, "-c", boot, *args]
