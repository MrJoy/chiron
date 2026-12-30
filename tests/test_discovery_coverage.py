"""A narrow runner selection cannot certify partial coverage of a frozen strategy."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "harness" / "discovery_check.py"
A, B = "tests/a.py", "tests/b.py"
BROAD = ("tests/*.py",)
SPLIT = (A, B)


def run(*args: str, cwd: Path = REPO) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, env={"PATH": os.environ["PATH"]}, text=True, capture_output=True,
        timeout=20,
    )


@pytest.fixture(scope="module")
def candidate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    # Reuse an existing revision in a clean local checkout without making any commits.
    tree = tmp_path_factory.mktemp("candidate")
    run("git", "clone", "--local", "--shared", "--quiet", str(REPO), str(tree)).check_returncode()
    revision = run("git", "rev-parse", "HEAD", cwd=tree)
    revision.check_returncode()
    return tree, revision.stdout.strip()


class Discovery:
    def __init__(self, root: Path, tree: Path, sha: str, globs: tuple[str, ...]):
        self.files = root / "files"
        (self.files / "tests").mkdir(parents=True)
        (self.files / A).write_text("def test_R1(): pass\n")
        (self.files / B).write_text("def test_extra(): pass\n")
        freeze = {
            "schema_version": "factory-tmux-lane-freeze/1",
            "export": {"files_directory": str(self.files)},
        }
        (root / "tmux-lanes").mkdir()
        (root / "tmux-lanes/tester-launch.jsonl").write_text(json.dumps(freeze) + "\n")
        strategy = root / "artifacts/testing-strategy.md"
        strategy.parent.mkdir()
        strategy.write_text(
            "planned-case: R1 Critical\n" + "".join(f"test-modules: {g}\n" for g in globs)
        )
        self.common = ("--root", str(root), "--candidate-sha", sha, "--strategy", str(strategy))
        self.tree = tree
        self.receipt = root / "discovery" / f"tester-{sha}.json"

    def check(
        self, *modules: str, pattern: str = A, skipped: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        # Supply controlled runner output through the CLI's inventory command seam.
        inventory = {
            "schema_version": "factory-test-inventory/1",
            "tests": [{"module": m, "name": "R1" if m == A else "extra"} for m in modules],
            "skipped": [{"module": m, "name": "extra"} for m in skipped],
        }
        return run(
            sys.executable, "-B", str(CLI), *self.common, "--tree", str(self.tree),
            "--pattern", pattern, "--", sys.executable, "-c", "import sys; print(sys.argv[1])",
            json.dumps(inventory),
        )

    def require(self) -> subprocess.CompletedProcess[str]:
        return run(sys.executable, "-B", str(CLI), "require", *self.common)


@pytest.fixture(params=[BROAD, SPLIT], ids=["wildcard", "separate"])
def discovery(
    tmp_path: Path, candidate: tuple[Path, str], request: pytest.FixtureRequest,
) -> Discovery:
    return Discovery(tmp_path, *candidate, request.param)


@pytest.mark.parametrize("pattern", [A, "tests/*.py"])
def test_complete_receipt_covers_both_modules(discovery: Discovery, pattern: str) -> None:
    result = discovery.check(A, B, pattern=pattern)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt == json.loads(discovery.receipt.read_text())
    assert sorted(receipt["modules"]) == [A, B]
    required = discovery.require()
    assert required.returncode == 0, required.stderr
    assert json.loads(required.stdout)["slots"] == ["tester"]


@pytest.mark.parametrize("skipped", [(), (B,)], ids=["missing", "skipped-only"])
def test_partial_retry_revokes_success(discovery: Discovery, skipped: tuple[str, ...]) -> None:
    previous = discovery.check(A, B, pattern="tests/*.py")
    assert previous.returncode == 0, previous.stderr
    assert discovery.receipt.is_file()
    result = discovery.check(A, skipped=skipped)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()
    assert discovery.require().returncode == 70


def test_require_rejects_partial_receipt(discovery: Discovery) -> None:
    result = discovery.check(A, B)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(discovery.receipt.read_text())
    receipt["modules"] = [A]
    discovery.receipt.write_text(json.dumps(receipt))
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


def test_require_needs_readable_export(discovery: Discovery) -> None:
    result = discovery.check(A, B, pattern="tests/*.py")
    assert result.returncode == 0, result.stderr
    discovery.files.rename(discovery.files.with_name("removed"))
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


def test_unmatched_pattern_fails_even_with_full_inventory(discovery: Discovery) -> None:
    result = discovery.check(A, B, pattern="tests/no_match.py")
    assert result.returncode == 70, result.stdout
    assert result.stderr.strip()
    assert not discovery.receipt.exists()


def test_pattern_adds_to_strategy(tmp_path: Path, candidate: tuple[Path, str]) -> None:
    discovery = Discovery(tmp_path, *candidate, (A,))
    result = discovery.check(A, pattern=B)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()


@pytest.mark.parametrize("globs", [BROAD, (B, A)], ids=["wildcard", "first-glob"])
def test_partial_inventory_cannot_create_receipt(
    tmp_path: Path, candidate: tuple[Path, str], globs: tuple[str, ...],
) -> None:
    discovery = Discovery(tmp_path, *candidate, globs)
    result = discovery.check(A)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()
    assert discovery.require().returncode == 70
