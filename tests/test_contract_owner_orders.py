"""U-chiron-2748-1 regression. K8/A1 count owners, while K13 covers the text as written.

Exercise the real commands at the file boundary and reuse their public main entry point
for longer histories so a stale decision can also be seen within a single process.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from contextlib import chdir
from pathlib import Path
from random import Random
from typing import Any, NamedTuple

import pytest

from harness.work_contract import main

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "work_contract.py"
COMMANDS = ("check", "tester", "coder")


class Reply(NamedTuple):
    code: int
    stdout: str
    stderr: str


@pytest.mark.parametrize(
    ("previous", "mentions"),
    [
        (["wing spots"], ["wing spots", "wing spots"]),
        (["wing spots", "wing spots"], ["wing spots", "  wing   spots  "]),
    ],
    ids=["exact", "spaced"],
)
def test_one_owner_keeps_every_mention_in_both_briefs(
    tmp_path: Path, previous: list[str], mentions: list[str]
) -> None:
    """Reject a self-conflict, a silently shortened brief or a revision ignoring the edit."""
    path = tmp_path / "contract.json"
    original = contract(("plate", previous))
    repeated = contract(("plate", mentions))
    guided = dict(repeated, guidance=[{"advice": "Use ink.", "reason": "Pigment lasts."}])

    before = read_commands(save(path, original))
    after = read_commands(save(path, repeated))
    with_guidance = read_commands(save(path, guided))

    repeated_revision = rendered_revision(after, repeated)
    # Even a spacing-only edit changes the contract text covered by K13.
    assert rendered_revision(before, original) != repeated_revision
    # K12/K13. Guidance distinguishes the readers but cannot change their revision.
    assert rendered_revision(with_guidance, guided) == repeated_revision


@pytest.mark.parametrize("seed", range(10))
def test_owner_orders(tmp_path: Path, capsys: pytest.CaptureFixture[str], seed: int) -> None:
    """Catch order-dependent ownership, suppressed conflicts and stale refusals after repair."""
    rng = Random(seed)
    fact, other, distinct = rng.sample(["wing spots", "wing bars", "wing edges", "tip spots"], 3)
    spaced = fact.replace(" ", "  \t")
    first, second = rng.sample(["plate", "atlas"], 2)
    mentions = [fact, other, fact, spaced]
    rng.shuffle(mentions)

    # Only the two outer components can dispute the fact. A longer name is a distinct fact.
    middle = ("frame", [f"{fact} count"])
    separate = (second, [distinct, distinct])
    edited_mentions = mentions[::-1]
    reordered = (first, edited_mentions)
    contested = [distinct, spaced, distinct]
    if seed % 2:
        contested.append(fact)
    claimant = (second, contested)
    clean = contract((first, [fact, other]), middle, (second, [distinct]))
    repeated = contract((first, mentions), middle, separate)
    edited = contract(reordered, middle, separate)
    reversed_conflict = contract(claimant, middle, reordered)
    two_conflicts = contract(reordered, middle, (second, [*contested, other]))
    # Both disputed facts appear in the first component. Either spelling of fact counts.
    conflict_order = (other, fact) if edited_mentions[0] == other else (fact, other)
    conflict = contract(reordered, middle, claimant)

    path = tmp_path / "editing" / "contract.json"
    saved = tmp_path / "saved" / "contract.json"
    path.parent.mkdir()
    saved.parent.mkdir()

    def read(source: Path) -> dict[str, Reply]:
        return read_commands(source, capsys, rng.sample(COMMANDS, len(COMMANDS)))

    unique = read(save(path, clean))
    duplicates = read(save(path, repeated))
    shuffled = read(save(path, edited))
    saved.write_bytes(path.read_bytes())
    backwards = read(save(path, reversed_conflict))
    both = read(save(path, two_conflicts))
    blocked = read(save(path, conflict))
    for _ in range(rng.randint(1, 3)):
        assert read(path) == blocked
    # A fresh process reopening the saved copy must see the same briefs as before the dispute.
    reopened = read_commands(saved)
    recovered = read(save(path, edited))
    reread = read(path)

    original_revision = rendered_revision(unique, clean)
    repeated_revision = rendered_revision(duplicates, repeated)
    reordered_revision = rendered_revision(shuffled, edited)
    assert len({original_revision, repeated_revision, reordered_revision}) == 3
    assert_conflicts(backwards, second, first, fact)
    assert_conflicts(both, first, second, *conflict_order)
    assert_conflicts(blocked, first, second, fact)
    assert reopened == recovered == reread == shuffled


@pytest.mark.parametrize(
    "claims",
    [["wing spots"], ["wing   spots"], ["wing spots", "wing   spots"]],
    ids=["exact", "spaced", "repeated"],
)
def test_different_owners_still_block_both_briefs(tmp_path: Path, claims: list[str]) -> None:
    """A normalized claim by a second component must not be discarded as a repeat."""
    disputed = contract(("plate", ["wing spots"]), ("atlas", claims))
    results = read_commands(save(tmp_path / "contract.json", disputed))
    assert_conflicts(results, "plate", "atlas", "wing spots")


def test_repetition_cannot_hide_an_open_question(tmp_path: Path) -> None:
    """K11. Resolving a false ownership gap must leave unrelated gaps in force."""
    pending = contract(("plate", ["wing spots", "wing spots"]))
    pending["questions"] = ["Which wing is visible?"]
    for reply in read_commands(save(tmp_path / "contract.json", pending)).values():
        assert (reply.code, reply.stdout) == (1, "")
        assert pending["questions"][0] in reply.stderr
        assert "owned by" not in reply.stderr


@pytest.mark.parametrize("error", ["JSON", "owns"])
def test_malformed_input_is_not_an_ownership_gap(tmp_path: Path, error: str) -> None:
    """A parse or shape error must not render, crash or return the gap exit code."""
    path = tmp_path / "contract.json"
    invalid = contract(("plate", ["wing spots"]))
    invalid["components"][0]["owns"] = "wing spots"
    path.write_text("{" if error == "JSON" else json.dumps(invalid), encoding="utf-8")
    for reply in read_commands(path).values():
        assert (reply.code, reply.stdout) == (2, "")
        assert error in reply.stderr
        assert "Traceback" not in reply.stderr


def contract(*owners: tuple[str, list[str]]) -> dict[str, Any]:
    return {
        "schema": "work-contract/1",
        "outcome": "Show a moth.",
        "done_when": [{"id": "D1", "statement": "Marks appear."}],
        "out_of_scope": [],
        "assumptions": [],
        "questions": [],
        "constraints": [],
        "components": [
            {
                "name": name,
                "purpose": "Show marks.",
                "criticality": "Standard",
                "owns": facts,
                "uses": [],
                "invariants": [],
                "operations": [],
            }
            for name, facts in owners
        ],
        "guidance": [],
    }


def save(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def read_commands(
    path: Path,
    capsys: pytest.CaptureFixture[str] | None = None,
    order: Sequence[str] = COMMANDS,
) -> dict[str, Reply]:
    contents = path.read_bytes()
    results = {}
    for action in order:
        args = ["check", str(path)] if action == "check" else ["brief", str(path), "--role", action]
        results[action] = invoke(path.parent, args, capsys)
        assert path.read_bytes() == contents
        assert list(path.parent.iterdir()) == [path]
    return results


def invoke(cwd: Path, args: list[str], capsys: pytest.CaptureFixture[str] | None) -> Reply:
    if capsys is not None:
        with chdir(cwd):
            code = main(args)
        return Reply(code, *capsys.readouterr())
    run = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        env={"PATH": os.defpath},
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return Reply(run.returncode, run.stdout, run.stderr)


def rendered_revision(results: dict[str, Reply], data: dict[str, Any]) -> str:
    check, tester, coder = results["check"], results["tester"], results["coder"]
    assert (check.code, tester.code, coder.code) == (0, 0, 0), results
    assert check.stderr == coder.stderr == ""
    if not data["guidance"]:
        assert tester.stderr == ""
    for item in data["guidance"]:
        for text in item.values():
            assert text in coder.stdout
            assert text not in tester.stdout + tester.stderr

    revision = printed_revision(check.stdout)
    done = data["done_when"][0]
    for brief in (tester.stdout, coder.stdout):
        assert printed_revision(brief) == revision
        assert data["outcome"] in brief
        assert f"{done['id']}: {done['statement']}" in brief
        sections = brief.split("## Component: ")[1:]
        for row, section in zip(data["components"], sections, strict=True):
            assert section.startswith(f"{row['name']} ({row['criticality']})\n")
            assert row["purpose"] in section
            _, label, facts = section.partition("Owns:\n")
            assert label
            assert facts.partition("\n\n")[0].splitlines() == [f"- {fact}" for fact in row["owns"]]
    return revision


def printed_revision(output: str) -> str:
    revisions = re.findall(r"\b[Rr]evision ([0-9a-f]{12})\b", output)
    assert len(revisions) == 1, output
    return revisions[0]


def assert_conflicts(results: dict[str, Reply], first: str, second: str, *facts: str) -> None:
    # Disputed facts and their owners must appear in the order first mentioned.
    expected = [f"- '{fact}' is owned by {first} and {second}" for fact in facts]
    for reply in results.values():
        assert (reply.code, reply.stdout) == (1, "")
        gaps = [
            line.partition(";")[0] for line in reply.stderr.splitlines() if line.startswith("- ")
        ]
        assert gaps == expected
