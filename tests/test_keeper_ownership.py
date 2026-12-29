"""Never two copies of a build, and never the wrong owner.

Invariant: a task is started only by the keeper that got its claim; a keeper rebuilt on the
same home continues the runs it has on record and starts none of them twice; a keeper whose
claim went to another owner stops its local run, keeps the work and never takes the task
back; and a claim is kept by progress or a declared wait, never by a process merely being
alive.

Real: the keeper, the file work source shared by every keeper in a test, git, the file
system. Doubles: the run driver (it scripts what each run looks like and records starts,
resumes and stops, which are the promised outcomes here) and the clock.
"""

from __future__ import annotations

import pytest

from harness.keeper import hold_state
from tests.keeper_support import OvertakenSource, SwitchableSource, World

OTHER = "host-b:keeper"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def test_a_second_keeper_on_the_same_tasks_file_starts_nothing_the_first_claimed(world):
    """Catches two machines building one task: the keeper that lost the claim must not
    prepare or start anything, and must not report the lost race as a failure."""
    world.add_task("t1", "alpha")
    second = world.sibling("keeper-home-b", OTHER)
    first_keeper, second_keeper = world.keeper(), second.keeper()

    first_keeper.tick()
    second_keeper.tick()
    second_keeper.tick()
    first_keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert second.driver.started == []
    assert not (second.home / "repos" / "alpha").exists()
    assert not (second.home / "handover" / "alpha").exists()
    kinds = {event["kind"] for event in second.events()}
    assert not kinds & {"start", "start-refused", "failure"}, kinds
    assert world.holder("t1") == world.worker


def test_a_task_offered_as_ready_but_claimed_first_by_another_is_not_built(world):
    """Catches the keeper building a task it was offered but did not get: between the
    offer and the claim another machine took it, the claim is refused as held, and a
    keeper that carries on regardless makes the second copy. Nothing may be prepared or
    started for it, it is not a failure, and the task behind it still starts.

    The test first shows the keeper really was offered the task, so it reached the claim."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    source = OvertakenSource(world.source(), world.source(), worker=OTHER, tasks=("t1",))
    keeper = world.keeper(source=source)

    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert source.offered[0] == ["t1", "t2"], "the keeper must have been offered t1"
    assert world.driver.started_names() == ["beta"]
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "alpha").exists(), f"{folder}/alpha was prepared"
    assert set(world.states(keeper)) == {"beta"}
    assert all(event["workstream"] != "alpha" for event in world.events()), world.events()
    assert not {event["kind"] for event in world.events()} & {"failure", "start-refused"}
    assert world.holder("t1") == OTHER, "the other machine's claim must be left alone"
    assert world.holder("t2") == world.worker


def test_two_keepers_sharing_a_tasks_file_start_each_task_exactly_once(world):
    """Catches a task started twice, or dropped, when two keepers divide one list."""
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    second = world.sibling("keeper-home-b", OTHER)
    first_keeper, second_keeper = world.keeper(slots=1), second.keeper(slots=3)

    for _ in range(3):
        first_keeper.tick()
        second_keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert sorted(second.driver.started_names()) == ["beta", "gamma"]
    assert world.ready_ids() == []


def test_a_rebuilt_keeper_continues_its_runs_and_starts_none_twice(world):
    """Catches a killed keeper (or a rebooted machine) coming back and starting second
    copies of builds that are still running, forgetting them, or rewriting its event log."""
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    world.start_working(world.keeper(slots=2), "alpha")
    log_before = (world.home / "events.jsonl").read_bytes()

    rebuilt = world.keeper(slots=2)
    rebuilt.tick()
    rebuilt.tick()

    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == [] and world.driver.stopped == []
    assert world.states(rebuilt) == {"alpha": "working", "beta": "held"}
    assert rebuilt.list()["occupied"] == 2
    assert (world.home / "events.jsonl").read_bytes().startswith(log_before)

    world.driver.finish("alpha")
    rebuilt.tick()
    rebuilt.tick()
    assert world.driver.started_names() == ["alpha", "beta", "gamma"]


def test_a_rebuilt_keeper_resumes_a_run_that_died_while_it_was_away(world):
    """Catches a build that died during the outage being started afresh (losing its work
    and conversation) or left dead."""
    world.add_task("t1", "alpha")
    world.start_working(world.keeper(), "alpha")
    world.driver.kill("alpha")

    rebuilt = world.keeper()
    rebuilt.tick()

    assert world.driver.started_names() == ["alpha"]
    assert world.driver.resumed == ["alpha"]
    [restart] = world.events("restart")
    assert restart["workstream"] == "alpha"
    assert (restart["detail"]["attempt"], restart["detail"]["why"]) == (1, "dead")


def test_the_restart_budget_is_not_refilled_by_rebuilding_the_keeper(world):
    """Catches a crash loop without end: a keeper that forgets how often it restarted a
    build each time it is itself restarted."""
    world.add_task("t1", "alpha")
    world.start_working(world.keeper(max_restarts=2), "alpha")

    for _ in range(4):
        world.driver.kill("alpha")
        rebuilt = world.keeper(max_restarts=2)
        rebuilt.tick()

    assert world.driver.resumed == ["alpha", "alpha"]
    assert len(world.events("failure")) == 1
    assert world.run(rebuilt, "alpha")["state"] == "failed"


def _lose_the_claim(world: World, keeper, *, by_sleeping: bool) -> None:
    """Let the keeper's lease on t1 lapse and have another machine take the task."""
    if by_sleeping:
        world.clock.advance(4000)
    else:
        world.pass_time(keeper, 900)
    world.source().claim("t1", OTHER, branch="keeper/alpha", lease_seconds=10**6)


@pytest.mark.parametrize("by_sleeping", [False, True], ids=["refresh-refused", "after-a-sleep"])
def test_a_run_whose_claim_went_to_another_owner_is_stopped_and_its_work_kept(
        world, by_sleeping):
    """Catches two machines carrying on with one task after a lease lapsed: the local run
    must be stopped (not resumed, not restarted), its files kept, the new owner's claim left
    alone, the loss reported with the new owner's name, and the slot given to other work.

    The first case finds out when a refresh is refused after new progress; the second when
    the machine wakes from a sleep longer than the lease, with no progress at all."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    work = world.home / "repos" / "alpha" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")
    _lose_the_claim(world, keeper, by_sleeping=by_sleeping)
    if not by_sleeping:
        world.driver.progress("alpha")

    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.stopped == ["alpha"]
    assert world.driver.resumed == []
    [lost] = world.events("claim-lost")
    assert (lost["workstream"], lost["task"]) == ("alpha", "t1")
    assert lost["detail"]["holder"] == OTHER
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    assert (world.home / "handover" / "alpha").is_dir()
    assert world.holder("t1") == OTHER
    assert world.driver.started_names() == ["alpha", "beta"], "the freed slot takes the next task"
    assert world.events("failure") == []


def test_a_run_that_is_merely_alive_loses_its_claim(world):
    """Catches a liveness heartbeat: a hung build whose process is still running would
    hold its task forever. With no commit, message or test result for longer than the
    lease, another machine must be able to take the task.

    The run is first held for a while, where its claim is rightly kept without a lease;
    that protection must end once it is accepted and working."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    keeper.tick()
    world.pass_time(keeper, 300)
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "working"

    world.pass_time(keeper, 1500)

    assert world.driver.runs["alpha"].alive
    assert world.holder("t1") is None


def test_a_run_that_makes_progress_keeps_its_claim(world):
    """Catches a working build losing its task to another machine because its progress
    did not refresh the claim."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")

    for _ in range(15):
        world.clock.advance(100)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.holder("t1") == world.worker
    assert world.events("claim-lost") == []


def test_a_run_held_for_acceptance_keeps_its_claim_without_being_chased(world):
    """Catches a build that is only waiting for a person to accept its explanation losing
    its task, being asked what it is waiting on, or being restarted. It waits for a person
    only once its explanation is open as a question."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=1000, answer_seconds=500)
    keeper.tick()
    world.driver.runs["alpha"].question = "I will build the total. Is that right?"

    world.pass_time(keeper, 6000)

    assert world.holder("t1") == world.worker
    assert world.run(keeper, "alpha")["state"] == "waiting"
    assert [event["detail"]["from"] for event in world.events("question")] == ["run"]
    assert world.events("restart") == []
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_silent_run_that_has_asked_nobody_anything_is_idle_not_waiting(world):
    """Catches a build that never explained itself sitting held for good: nobody was asked,
    so nobody will answer, yet its claim is kept and its slot is taken. It must be asked,
    then restarted from the ordinary budget, then given back, and stay held throughout."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=10**6, quiet_seconds=1000,
                          answer_seconds=500, max_restarts=1)
    keeper.tick()
    told_before = len(world.driver.messages_for("alpha"))
    world.pass_time(keeper, 1100)

    [asked] = world.events("question")
    assert asked["detail"]["from"] == "keeper"
    assert len(world.driver.messages_for("alpha")) == told_before + 1
    assert world.run(keeper, "alpha")["state"] == "quiet"

    world.pass_time(keeper, 500)
    assert world.driver.resumed == ["alpha"]
    assert hold_state(world.home / "runs" / "alpha") == "held", "asking releases no hold"

    world.pass_time(keeper, 1700)
    assert len(world.events("failure")) == 1
    assert world.holder("t1") is None
    assert world.driver.started_names() == ["alpha", "beta"], "the slot goes to other work"


def test_an_accepted_answer_to_the_keepers_question_puts_a_held_run_to_work(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper(quiet_seconds=1000, answer_seconds=500)
    keeper.tick()
    world.pass_time(keeper, 1100)
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    assert world.run(keeper, "alpha")["state"] == "working"
    world.pass_time(keeper, 600)
    assert world.driver.stopped == []


def _bring_alpha_to(world: World, keeper, state: str) -> None:
    """Put the build of t1 into one of the live states, by conditions only."""
    keeper.tick()
    if state == "held":
        return
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    keeper.tick()
    if state == "quiet":
        world.pass_time(keeper, 1000)
    elif state in ("waiting", "parked"):
        world.driver.runs["alpha"].question = "Which region?"
        keeper.tick()
        keeper.tick()
    elif state == "limit":
        world.driver.runs["alpha"].usage_limit = True
        keeper.tick()
    elif state == "dead":
        world.driver.sign_in_needed = True
        world.driver.kill("alpha")
        keeper.tick()
        world.driver.sign_in_needed = False


@pytest.mark.parametrize(
    "state", ["held", "working", "quiet", "waiting", "parked", "limit", "dead"])
def test_a_task_given_to_another_worker_stops_the_local_run_in_whatever_state_it_is(
        world, state):
    """Catches two machines building one task because the keeper only finds out who owns
    it at certain moments (after new progress, or after a long sleep). Here the task goes
    to another worker with no progress at all and one pass 100 s later, well inside a
    sleep gap: the very next pass must stop the local run, keep its work, say who has the
    task now and free the slot, and it must not resume, restart or fail the run.

    Each case first shows the run really was in the named state."""
    world.add_task("t1", "alpha")
    if state == "parked":
        world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, quiet_seconds=1000, answer_seconds=10**6,
                          lease_seconds=10**6)
    _bring_alpha_to(world, keeper, state)
    assert world.run(keeper, "alpha")["state"] == state
    work = world.home / "repos" / "alpha" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")
    stopped_before = list(world.driver.stopped)

    world.hand_to("t1", "alpha", OTHER)
    world.clock.advance(100)
    keeper.tick()

    assert world.run(keeper, "alpha")["state"] == "lost"
    assert world.driver.stopped == [*stopped_before, "alpha"]
    keeper.tick()
    world.pass_time(keeper, 200)

    assert world.driver.stopped == [*stopped_before, "alpha"]
    assert world.driver.resumed == []
    [lost] = world.events("claim-lost")
    assert (lost["workstream"], lost["task"]) == ("alpha", "t1")
    assert lost["detail"]["holder"] == OTHER
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    assert (world.home / "handover" / "alpha").is_dir()
    assert (world.home / "runs" / "alpha").is_dir()
    assert world.holder("t1") == OTHER, "the new owner's claim must be left alone"
    assert world.events("failure") == [] and world.events("restart") == []
    assert keeper.list()["occupied"] == (1 if state == "parked" else 0), "the slot is freed"
    assert world.driver.started_names() == (
        ["alpha", "beta"] if state == "parked" else ["alpha"])


def _lapse_and_lose(world: World, keeper) -> None:
    """A working build makes no progress, its lease runs out, another machine takes it."""
    world.pass_time(keeper, 700)
    assert world.source().holder("t1") is None, "the lease should have run out by now"
    assert world.driver.stopped == [], "a task with no holder is no reason to stop a run"
    assert world.run(keeper, "alpha")["state"] == "working"
    world.source().claim("t1", OTHER, branch="keeper/alpha", lease_seconds=10**6)


def test_a_lapsed_claim_taken_by_another_is_noticed_on_the_next_pass_without_progress(
        world):
    """Catches the window in which a quiet build and the machine that took its task both
    run: no new progress to trigger a refresh, and a gap between passes (100 s) far too
    short to count as a sleep. The loss must still be acted on at that next pass, and the
    freed slot goes to the next task."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    _lapse_and_lose(world, keeper)

    world.clock.advance(100)
    keeper.tick()

    assert world.driver.stopped == ["alpha"]
    assert world.run(keeper, "alpha")["state"] == "lost"
    [lost] = world.events("claim-lost")
    assert lost["detail"]["holder"] == OTHER
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == []
    assert world.holder("t1") == OTHER


def test_a_dead_run_whose_task_went_to_another_is_not_resumed(world):
    """Catches the second copy made by a restart: the build died, and in the same moment
    its task already belongs to another machine. Ownership is read before the resume, so
    no resume happens and no restart is recorded or spent."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    _lapse_and_lose(world, keeper)
    world.driver.kill("alpha")

    world.clock.advance(100)
    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.resumed == []
    assert world.events("restart") == [] and world.events("failure") == []
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("lost", 0)
    [lost] = world.events("claim-lost")
    assert lost["detail"]["holder"] == OTHER
    assert world.holder("t1") == OTHER


def _give_up_the_claim(world: World) -> None:
    world.source().release("t1", world.worker, note="taken back", branch="keeper/alpha")


def test_a_dead_run_whose_claim_was_given_up_takes_it_back_before_it_resumes(world):
    """Catches a build restarted with nobody holding its task, so another machine can
    start the same work beside it."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    _give_up_the_claim(world)
    world.driver.kill("alpha")
    keeper.tick()

    assert world.driver.resumed == ["alpha"]
    assert world.holder("t1") == world.worker


def test_a_dead_run_is_not_resumed_on_terms_that_changed_after_its_claim_was_given_up(world):
    """Catches a restart that carries on with old instructions once the task says
    something else and is no longer this machine's."""
    entry = world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    _give_up_the_claim(world)
    entry["title"] = "Build something else"
    world.write_tasks()
    world.driver.kill("alpha")
    keeper.tick()

    assert world.driver.resumed == []
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert world.holder("t1") is None


def test_a_dead_run_waits_while_nobody_can_say_who_holds_its_task(world):
    """Catches a restart made blind during an outage. It must resume once the source
    answers, with no restart spent on the wait."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(slots=1, source=source)
    world.start_working(keeper, "alpha")
    source.reachable = False
    world.driver.kill("alpha")
    world.pass_time(keeper, 300)

    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("dead", 0)
    assert world.driver.resumed == []
    source.reachable = True
    keeper.tick()
    assert world.driver.resumed == ["alpha"]


def test_a_quiet_run_is_not_stopped_while_nobody_can_say_who_holds_its_task(world):
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source, quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha")
    world.pass_time(keeper, 1100)
    source.reachable = False
    world.pass_time(keeper, 900)
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_run_that_completes_after_its_lease_ran_out_still_finishes_its_task(world):
    """Catches finished work being recorded as lost, and built again elsewhere."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    world.pass_time(keeper, 700)
    assert world.source().holder("t1") is None
    world.driver.finish("alpha")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert world.holder("t1") == "<already-done>"
