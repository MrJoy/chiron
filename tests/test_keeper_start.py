"""What the keeper checks before a build starts, and what it prepares for one.

Invariant: nothing starts that was not approved as written. A task with no recorded
approval, a specification that no longer matches its fingerprint, or a handover with a file
missing is refused with its own reason, is not claimed, gets nothing prepared, and does not
hold up the tasks behind it. A task that passes gets a clean clone of its own (the owner's
checkout is never changed), a private copy of the handover beside the run, and a task text
that carries the handover whole and in order. The build is held until its Validator's
explanation is accepted.

Real: the keeper, the file work source, git, the file system. Double: the run driver, which
records the start the keeper asked for and the task text as it stood at that moment.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from harness.keeper import Keeper, Refused, hold_state
from tests.keeper_support import (
    NO_KEY,
    ORDER,
    SPECIFICATION,
    TIMESTAMP,
    World,
    git,
    handover_files,
    is_temporary,
    iso,
)


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def _change_specification(world: World, task_id: str) -> None:
    spec = world.handover_source(task_id) / SPECIFICATION
    spec.write_text(spec.read_text(encoding="utf-8") + "3. Also delete the audit log.\n",
                    encoding="utf-8")


def _drop_handover_file(world: World, task_id: str, name: str = "0-read-me-first.md") -> None:
    (world.handover_source(task_id) / name).unlink()


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


CASES = {
    "approval-key-absent": (NO_KEY, None, "no-approval"),
    "approval-null": (None, None, "no-approval"),
    "approval-without-by": ({"at": "2026-12-28T20:48:00Z", "source": "a chat"}, None,
                            "no-approval"),
    "specification-edited-after-approval": (..., _change_specification,
                                            "specification-changed"),
    "handover-file-missing": (..., _drop_handover_file, "handover-incomplete"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_task_that_fails_its_check_is_refused_with_its_reason_and_nothing_is_taken(
        world, case):
    """Catches unapproved or altered work being started, a refusal that hides which check
    failed, a refused task left claimed or half prepared, a bad task blocking the good one
    behind it, and the refusal being repeated on every pass."""
    approval, damage, reason = CASES[case]
    if approval is ...:
        world.add_task("t-bad", "bad")
    else:
        world.add_task("t-bad", "bad", approval=approval)
    if damage is not None:
        damage(world, "t-bad")
    world.add_task("t-good", "good")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["good"]
    refused = world.events("start-refused")
    assert len(refused) == 1, refused
    assert (refused[0]["task"], refused[0]["workstream"]) == ("t-bad", "bad")
    assert refused[0]["detail"]["reason"] == reason
    if reason == "handover-incomplete":
        assert list(refused[0]["detail"]["missing"]) == ["0-read-me-first.md"]
    assert world.ready_ids() == ["t-bad"], "the refused task must stay unclaimed"
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "bad").exists(), f"{folder}/bad was prepared"
    assert set(world.states(keeper)) == {"good"}
    assert [event["workstream"] for event in world.events("start")] == ["good"]


def test_the_first_failing_check_names_the_refusal(world):
    """Catches the checks running in another order, so the owner is told to fix the wrong
    thing: approval is checked before the fingerprint, the fingerprint before the files."""
    world.add_task("t-all", "all-three", approval=NO_KEY)
    _change_specification(world, "t-all")
    _drop_handover_file(world, "t-all")
    world.add_task("t-two", "last-two")
    _change_specification(world, "t-two")
    _drop_handover_file(world, "t-two")

    world.keeper().tick()

    reasons = {event["task"]: event["detail"]["reason"]
               for event in world.events("start-refused")}
    assert reasons == {"t-all": "no-approval", "t-two": "specification-changed"}
    assert world.driver.started == []


def test_a_refused_task_starts_once_its_handover_is_complete(world):
    """Catches a refusal that sticks after the owner has put the missing file back."""
    world.add_task("t1", "alpha")
    missing = world.handover_source("t1") / "0-read-me-first.md"
    kept = missing.read_bytes()
    missing.unlink()
    keeper = world.keeper()
    keeper.tick()
    assert world.driver.started == []

    missing.write_bytes(kept)
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert len(world.events("start-refused")) == 1


def test_a_task_for_a_workstream_name_already_live_is_refused(world):
    """Catches two builds answering to one name, so a message or a stop meant for one
    reaches the other."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "alpha")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert [event["task"] for event in world.events("start")] == ["t1"]
    refused = world.events("start-refused")
    assert [(event["task"], event["detail"]["reason"]) for event in refused] == [
        ("t2", "name-in-use")]
    assert world.ready_ids() == ["t2"]


def _checkout_snapshot(repo) -> dict[str, object]:
    return {
        "head": git(repo, "rev-parse", "HEAD"),
        "branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "refs": git(repo, "for-each-ref"),
        "status": git(repo, "status", "--porcelain"),
        "files": {path.name: path.read_bytes() for path in sorted(repo.iterdir())
                  if path.is_file()},
    }


def test_the_run_gets_a_clean_clone_of_its_own_and_the_checkout_is_untouched(world):
    """Catches a build started inside the owner's own checkout, a clone that carries the
    owner's unsaved edits, one on the wrong branch, one that still leans on the owner's
    repository, and any change at all to that repository."""
    committed = (world.repo / "README.md").read_bytes()
    (world.repo / "README.md").write_text("the owner's unsaved edit\n", encoding="utf-8")
    (world.repo / "scratch.txt").write_text("untracked notes\n", encoding="utf-8")
    before = _checkout_snapshot(world.repo)
    world.add_task("t1", "alpha")
    keeper = world.keeper()

    keeper.tick()

    clone = world.home / "repos" / "alpha"
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "keeper/alpha"
    assert git(clone, "rev-parse", "HEAD") == before["head"]
    assert git(clone, "status", "--porcelain") == ""
    assert (clone / "README.md").read_bytes() == committed
    assert not (clone / "scratch.txt").exists()
    common = git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir")
    assert clone.resolve() in Path(common).resolve().parents, (
        "the clone must own its git directory, not share the owner's")
    alternates = Path(common) / "objects" / "info" / "alternates"
    assert not alternates.exists() or not alternates.read_text(encoding="utf-8").strip()
    assert _checkout_snapshot(world.repo) == before

    [call] = world.driver.started
    assert call.name == "alpha"
    assert call.repo.resolve() == clone.resolve()


def test_the_handover_is_copied_private_beside_the_run_and_carried_whole_in_order(world):
    """Catches a Validator that never gets the conversation, gets it cut or reordered, or
    gets it from a folder others can read or that sits inside the repository."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()

    keeper.tick()

    texts = handover_files("alpha")
    copy = world.home / "handover" / "alpha"
    clone = world.home / "repos" / "alpha"
    assert mode(world.home) == 0o700
    assert mode(copy) == 0o700
    for name in ORDER:
        assert (copy / name).read_bytes() == texts[name].encode("utf-8")
        assert mode(copy / name) == 0o600
        assert not (clone / name).exists()

    [call] = world.driver.started
    places = []
    for name in ORDER:
        assert texts[name] in call.task_text, f"{name} is not carried whole and unchanged"
        places.append(call.task_text.index(texts[name]))
    assert places == sorted(places), "conversation first, then the specification, then the rest"
    preamble = call.task_text[: places[0]]
    assert str(copy) in preamble or str(copy.resolve()) in preamble, (
        "the text before the handover must point the Validator at the copied folder")

    [started] = world.events("start")
    assert (started["workstream"], started["task"]) == ("alpha", "t1")
    assert started["ts"] == iso(world.clock.now)
    assert started["detail"]["branch"] == "keeper/alpha"
    run_root = world.home / "runs" / "alpha"
    assert Path(started["detail"]["run_root"]).resolve() == run_root.resolve()

    listing = keeper.list()
    assert (listing["slots"], listing["occupied"], listing["paused"]) == (3, 1, False)
    listed = world.run(keeper, "alpha")
    assert (listed["task"], listed["state"], listed["restarts"]) == ("t1", "held", 0)
    assert (listed["branch"], listed["question"]) == ("keeper/alpha", None)
    assert Path(listed["run_root"]).resolve() == run_root.resolve()
    assert TIMESTAMP.match(listed["since"])


def test_a_specification_changed_after_the_start_does_not_touch_the_running_build(world):
    """Catches a running build being stopped, refused or handed the unapproved new text
    when the owner edits the specification mid-run; it keeps the version it was approved
    with, and is still resumed if it dies."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    approved = handover_files("alpha")[SPECIFICATION].encode("utf-8")

    _change_specification(world, "t1")
    world.pass_time(keeper, 300)
    world.driver.kill("alpha")
    keeper.tick()

    assert (world.home / "handover" / "alpha" / SPECIFICATION).read_bytes() == approved
    assert world.driver.stopped == []
    assert world.events("start-refused") == []
    assert world.driver.started_names() == ["alpha"]
    assert world.driver.resumed == ["alpha"]


def test_a_kept_run_is_held_until_its_own_explanation_is_accepted(world, tmp_path):
    """Catches a Coder or Tester being allowed to start before the Validator's explanation
    was accepted, one build's acceptance releasing another, an acceptance forgotten when
    the keeper is rebuilt, and a run the keeper never started being held."""
    elsewhere = tmp_path / "someone-elses-run"
    elsewhere.mkdir()
    (elsewhere / "task.md").write_text("started by hand\n", encoding="utf-8")
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper()

    keeper.tick()

    alpha, beta = world.home / "runs" / "alpha", world.home / "runs" / "beta"
    assert hold_state(elsewhere) == "none"
    assert (hold_state(alpha), hold_state(beta)) == ("held", "held")
    assert world.states(keeper) == {"alpha": "held", "beta": "held"}

    keeper.accept("alpha", by="owner", source="the planning talk, 21:05")
    keeper.tick()

    assert (hold_state(alpha), hold_state(beta)) == ("accepted", "held")
    assert world.states(keeper) == {"alpha": "working", "beta": "held"}
    [accepted] = world.events("accepted")
    assert accepted["workstream"] == "alpha"
    assert (accepted["detail"]["by"], accepted["detail"]["source"]) == (
        "owner", "the planning talk, 21:05")

    with pytest.raises(Refused) as unknown:
        keeper.accept("gamma", by="owner", source="the planning talk")
    assert unknown.value.reason == "unknown-workstream"
    assert sorted(unknown.value.detail["live"]) == ["alpha", "beta"]

    rebuilt = world.keeper()
    rebuilt.tick()
    assert (hold_state(alpha), hold_state(beta)) == ("accepted", "held")
    assert world.states(rebuilt) == {"alpha": "working", "beta": "held"}
    assert elsewhere.is_dir() and hold_state(elsewhere) == "none"


def test_a_temporary_home_is_refused_unless_it_is_allowed(world):
    """Catches builds kept in a folder the machine clears on reboot, where a restart would
    lose every run's work."""
    if not is_temporary(world.home.parent):
        pytest.skip("this check needs pytest's tmp_path to be inside a temporary folder")
    world.add_task("t1", "alpha")

    with pytest.raises(Refused) as refusal:
        keeper = Keeper(world.home, world.source(), world.driver, worker=world.worker,
                        clock=world.clock, disk_free=lambda _path: world.free_bytes)
        keeper.tick()

    assert refusal.value.reason == "temporary-home"
    assert world.driver.started == []
    assert world.ready_ids() == ["t1"]
    assert not world.home.exists(), "a refused home must not be created"


UPSTREAM = "https://unreachable.invalid/team/project.git"


def test_the_clone_points_at_the_repository_s_own_upstream_without_contacting_it(world):
    """Catches a build whose pull request would go to the owner's local checkout instead
    of the project's real upstream, and a start that fails or hangs because it tried to
    reach that upstream. The address here cannot be reached, so a start proves no contact."""
    git(world.repo, "remote", "add", "origin", UPSTREAM)
    before = _checkout_snapshot(world.repo)
    world.add_task("t1", "alpha")

    world.keeper().tick()

    assert world.driver.started_names() == ["alpha"]
    clone = world.home / "repos" / "alpha"
    assert git(clone, "remote", "get-url", "origin") == UPSTREAM
    assert git(clone, "rev-parse", "HEAD") == before["head"]
    assert git(world.repo, "remote", "get-url", "origin") == UPSTREAM
    assert _checkout_snapshot(world.repo) == before
