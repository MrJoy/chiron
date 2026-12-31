"""The operator's rules engine decides what may start; Factory asks it and obeys.

The engine here is a stub that speaks signet-judge/1 and keeps what it was asked, so these
tests cover the asking and the obeying, never the judging.
"""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness import model_settings, run_policy
from tests.test_harness_scripts import _ignite_and_launcher, read_chain

HARNESS = Path(run_policy.__file__).parent
ENGINE = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).parent
assert sys.argv[1:3] == ["judge", "--rules"], sys.argv
calls = json.load(sys.stdin)["calls"]
with (here / "asked.jsonl").open("a") as log:
    log.write(json.dumps(calls) + "\\n")
answers = json.loads(pathlib.Path(sys.argv[3]).read_text())
if "broken" in answers:
    sys.exit("signet-eval judge: " + answers["broken"])
print(json.dumps({{"schema": "signet-judge/1", "rules": {{"version": 7, "sha256": "ab" * 32}},
    "answers": [{{"tool_name": call["tool_name"], "rule": None, "reason": None,
                  "decision": "allow", **answers.get(call["tool_name"], {{}})}}
                for call in calls]}}))
"""
NO_FAST = "-c features.fast_mode=false -c service_tier=default"
FAST = "-c features.fast_mode=true -c service_tier=fast"
FAST_RULE = {run_policy.FAST: {"rule": "launch_week", "reason": "launch week"}}
REFUSE = {run_policy.START: {"decision": "deny", "rule": "no_big_models",
                             "reason": "Big models are off this week"}}


@pytest.fixture
def rules(tmp_path):
    """Configure the stub engine; call it with the answers it should give."""
    folder = tmp_path / "rules"
    folder.mkdir()
    engine = folder / "engine"
    engine.write_text(ENGINE.format(python=sys.executable))
    engine.chmod(0o755)
    config = folder / "config.toml"
    config.write_text(f'[run_rules]\nfile = "{folder / "answers.json"}"\nengine = "{engine}"\n')

    def answer(**answers):
        (folder / "answers.json").write_text(json.dumps(answers))
        return {"FACTORY_CONFIG": str(config), "PATH": os.environ["PATH"]}

    answer.asked = lambda: [json.loads(line) for line in
                            (folder / "asked.jsonl").read_text().splitlines()]
    answer.folder = folder
    return answer


def known(**changes):
    return lambda: {"project": "acme/web", "run": "r1", "role": "coder", "model": "big",
                    **changes}


def test_without_rules_nothing_is_asked_or_found(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("")

    def never():
        raise AssertionError("no rules, so no facts")

    decision = run_policy.decide(never, environ={"FACTORY_CONFIG": str(config)})
    assert decision == run_policy.Decision()
    assert run_policy.codex_arguments(decision.fast) == []
    assert run_policy.claude_environment(decision.fast) == {}


@pytest.mark.parametrize(("answers", "fast"), [
    ({}, "off"),  # allowed only by the rules' default: Fast costs more, so a rule must say so
    (FAST_RULE, "on"),
    ({run_policy.FAST: {"decision": "ask", "rule": "maybe", "reason": "unsure"}}, "off"),
])
def test_fast_is_on_only_when_a_rule_allows_it(rules, answers, fast):
    decision = run_policy.decide(known(), environ=rules(**answers))
    assert (decision.fast, decision.version) == (fast, 7)
    assert decision.digest == "sha256:" + "ab" * 32


@pytest.mark.parametrize("said", ["deny", "ask"])
def test_a_refusal_says_which_rule_why_and_the_way_on(rules, said):
    env = rules(**{run_policy.START: {**REFUSE[run_policy.START], "decision": said}})
    with pytest.raises(run_policy.PolicyRefusal) as refused:
        run_policy.decide(known(), environ=env)
    for word in ("v7", "coder", "big", "acme/web", "no_big_models",
                 "Big models are off this week", "answers.json"):
        assert word in str(refused.value)
    # What already started is never stranded by a rule that came later.
    assert run_policy.decide(known(), resume=True, environ=env).fast == "off"


@pytest.mark.parametrize("break_it", [
    lambda folder: (folder / "engine").unlink(),
    lambda folder: (folder / "engine").write_text("#!/bin/sh\necho hello\n"),
    lambda folder: (folder / "engine").write_text("#!/bin/sh\ntrue\n"),
    lambda folder: (folder / "engine").write_text(
        "#!/bin/sh\necho '{\"schema\": \"signet-judge/2\"}'\n"),
    lambda folder: (folder / "answers.json").write_text('{"broken": "unknown field `modle`"}'),
    lambda folder: (folder / "answers.json").write_text(
        json.dumps({run_policy.START: {"decision": "perhaps"}})),
], ids=["no engine", "not json", "silent", "another protocol", "broken rules", "unknown word"])
def test_no_usable_answer_starts_nothing_new_and_strands_nothing(rules, break_it):
    env = rules()
    break_it(rules.folder)
    with pytest.raises(run_policy.PolicyRefusal, match="nothing starts"):
        run_policy.decide(known(), environ=env)
    decision = run_policy.decide(known(), resume=True, environ=env)
    assert decision.fast == "off" and decision.warning


@pytest.mark.parametrize("section", [
    "[run_rules]\n", '[run_rules]\nengine = "e"\n', '[run_rules]\nfile = ""\n',
    '[run_rules]\nfile = "f"\nfolder = "g"\n', 'run_rules = "f"\n',
])
def test_a_mistyped_section_is_an_error_and_not_an_absent_one(tmp_path, section):
    config = tmp_path / "config.toml"
    config.write_text(section)
    with pytest.raises(ValueError, match="run_rules"):
        model_settings.configuration({"FACTORY_CONFIG": str(config)})


@pytest.mark.parametrize(("origin", "project"), [
    ("git@github.com:acme/web.git", "acme/web"), ("https://github.com/acme/web", "acme/web"),
    ("", "checkout"),
])
def test_facts_name_the_project_and_are_all_present(tmp_path, origin, project):
    repository = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    if origin:
        subprocess.run(["git", "-C", str(repository), "remote", "add", "origin", origin],
                       check=True)
    found = run_policy.facts(run="r1", repository=repository, role="coder",
                             agent="codex-interactive", model="", effort="")
    assert (found["project"], found["agent"], found["model"]) == (project, "codex", "")
    assert set(found) == {"project", "person", "email", "run", "machine", "role", "agent",
                          "model", "effort", "day"}
    assert 20260101 < found["day"] < 99991231


def test_shell_and_python_give_codex_the_same_settings():
    for fast in ("off", "on", "none", ""):
        shell = subprocess.run(
            ["bash", "-c", f'. "{HARNESS / "run_context.sh"}"; factory_policy_codex_args "$1"',
             "x", fast], capture_output=True, text=True, check=True).stdout
        assert shell.split() == run_policy.codex_arguments(fast)


def _window(tmux_log, role):
    return next(line for line in tmux_log.read_text().splitlines() if f"-n {role}" in line)


def test_a_lane_is_refused_before_it_starts_and_an_allowed_one_records_its_rules(
        tmp_path, rules):
    env = rules()
    root, _, tmux_log, launch = _ignite_and_launcher(
        tmp_path, "Start under rules.", {"FACTORY_CONFIG": env["FACTORY_CONFIG"]})

    rules(**REFUSE)
    refused = launch("coder", "--model", "big")
    assert refused.returncode == run_policy.REFUSED
    assert "no_big_models" in refused.stderr and "Big models are off" in refused.stderr
    assert "remediation: change what you start" in refused.stderr
    assert "-n coder" not in tmux_log.read_text()

    rules()
    assert launch("coder", "--model", "small").returncode == 0
    assert NO_FAST in _window(tmux_log, "coder")
    row = read_chain(root / "tmux-lanes" / "coder-launch.jsonl")[-1]["run_policy"]
    assert (row["version"], row["digest"], row["fast"]) == (7, "sha256:" + "ab" * 32, "off")
    asked = rules.asked()[-1]
    assert [call["tool_name"] for call in asked] == [run_policy.START, run_policy.FAST]
    assert asked[0]["tool_input"]["role"] == "coder"
    assert asked[0]["tool_input"]["agent"] == "codex"
    assert asked[0]["tool_input"]["model"] == "small"

    rules(**FAST_RULE)
    assert launch("tester").returncode == 0
    assert FAST in _window(tmux_log, "tester")


def test_a_refused_coordinator_opens_no_window_and_a_restart_is_never_refused(
        tmp_path, rules, monkeypatch):
    from harness import run_record

    env = rules()
    root, _, tmux_log, _ = _ignite_and_launcher(
        tmp_path, "Start coordinators under rules.", {"FACTORY_CONFIG": env["FACTORY_CONFIG"]})
    launchers = [path.read_text() for path in (root / "validator").glob("launch-*.sh")]
    assert launchers and all(
        " ".join(run_policy.codex_arguments("off")) in " ".join(shlex.split(text))
        for text in launchers)
    rows = [json.loads(line) for line in
            (root / run_record.POLICY_LOG).read_text().splitlines()]
    assert {(row["role"], row["version"], row["fast"]) for row in rows} == {
        ("validator", 7, "off"), ("orchestrator", 7, "off")}

    monkeypatch.setenv("FACTORY_CONFIG", env["FACTORY_CONFIG"])
    document = json.loads((root / "harness.json").read_text())
    same = {"agent": "codex", "model": "", "effort": ""}
    rules(**REFUSE)
    (root / "validator-process.json").unlink(missing_ok=True)
    with pytest.raises(run_policy.PolicyRefusal):
        run_record._coordinator_policy(root, document, "validator", same)
    # It has run before: the same seat comes back, a different one is a new choice.
    (root / "validator-process.json").write_text("{}")
    assert run_record._coordinator_policy(root, document, "validator", same).fast == "off"
    with pytest.raises(run_policy.PolicyRefusal):
        run_record._coordinator_policy(root, document, "validator", {**same, "model": "big"})
