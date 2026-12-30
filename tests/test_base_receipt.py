"""Public receipt and evidence contracts from BASE-RECEIPT.md."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
from dataclasses import asdict, replace
from pathlib import Path

import pytest

WRITER = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path.resolve()
    work = root / "work"
    work.mkdir()
    return work, {
        "PATH": os.environ["PATH"],
        "TMPDIR": str(root),
        "GIT_CEILING_DIRECTORIES": str(root),
        "HARNESS_DIR": str(root / "evidence"),
    }


def git(workspace, *args):
    work, env = workspace
    return subprocess.run(
        ["git", *args], cwd=work, env=env, capture_output=True, text=True, check=True
    ).stdout.strip()


def commit(workspace):
    git(workspace, "add", "-A")
    git(workspace, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "snapshot")
    return git(workspace, "rev-parse", "HEAD")


@pytest.fixture
def repo(workspace):
    work, env = workspace
    git(workspace, "init", "-q")
    (work / ".gitignore").write_text("*.skip\n.factory/\n")
    (work / "tracked").write_text("initial")
    env["HARNESS_BASE_SHA"] = commit(workspace)
    return workspace


def row_hash(row):
    body = {key: value for key, value in row.items() if key != "hash"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def record(workspace, *command, code=0, output="", warning=False):
    work, env = workspace
    receipts = Path(env.get("HARNESS_DIR", work / ".factory")) / "receipts"
    chain = receipts / "chain.jsonl"
    before = chain.read_bytes() if chain.exists() else b""
    result = subprocess.run(
        ["bash", str(WRITER), *command], cwd=work, env=env, capture_output=True, text=True
    )
    assert result.returncode == code, result.stderr
    if warning:
        assert result.stderr.strip(), "expected a warning on stderr"
    else:
        assert result.stderr == ""
    after = chain.read_bytes()
    assert after.startswith(before)
    [line] = after[len(before):].splitlines()
    row = json.loads(line)
    if before:
        assert row["prev_hash"] == json.loads(before.splitlines()[-1])["hash"]
    assert row["hash"] == row_hash(row)
    assert row["exit"] == code
    assert row["id"]
    assert result.stdout.splitlines() == [f"{row['id']} exit={code}"]
    assert (receipts / f"{row['id']}.log").read_text() == output
    return row


def check_evidence(row, head, base=None, paths=None):
    assert row["git_head"] == row["head_sha"] == head
    assert row["base_sha"] == base
    assert row["changed_paths"] == paths
    if paths is None:
        assert row["changed_paths_digest"] is None
        for key in ("disturbed_surface_ids", "surface_map_digest", "unmapped_paths"):
            assert row[key] is None
    else:
        encoded = b"".join(path.encode("utf-8") + b"\0" for path in paths)
        assert row["changed_paths_digest"] == hashlib.sha256(encoded).hexdigest()


def test_clean_then_omitted_base_appends_in_default_directory(repo):
    work, env = repo
    del env["HARNESS_DIR"]
    head = env["HARNESS_BASE_SHA"]
    check_evidence(record(repo, "true"), head, head, [])
    del env["HARNESS_BASE_SHA"]
    (work / "extra").touch()
    check_evidence(record(repo, "false", code=1), head)


def test_b4_failed_command_and_recovery_keep_distinct_chained_evidence(repo):
    work, env = repo
    base = env["HARNESS_BASE_SHA"]
    (work / "added").touch()
    head = commit(repo)
    failed = record(
        repo, "bash", "-c", 'echo "$1"; echo error >&2; touch leftover; exit 17',
        "fixture", "two words", code=17, output="two words\nerror\n",
    )
    check_evidence(failed, head, base, ["added", "leftover"])

    env["HARNESS_BASE_SHA"] = head
    recovered = record(repo, "rm", "leftover")
    check_evidence(recovered, head, head, [])
    assert not (work / "leftover").exists()
    assert failed["id"] != recovered["id"]
    first_log = Path(env["HARNESS_DIR"]) / "receipts" / f"{failed['id']}.log"
    assert first_log.read_bytes() == b"two words\nerror\n"


def test_append_preserves_legacy_receipt(repo):
    _, env = repo
    chain = Path(env["HARNESS_DIR"]) / "receipts" / "chain.jsonl"
    chain.parent.mkdir(parents=True)
    old = {"id": "R-old", "prev_hash": "0" * 64, "changed_paths": ["a", "b"],
           "changed_paths_digest": hashlib.sha256(b"a\nb").hexdigest()}
    old["hash"] = row_hash(old)
    chain.write_text(json.dumps(old) + "\n")
    head = env["HARNESS_BASE_SHA"]
    check_evidence(record(repo, "true"), head, head, [])


def test_builtin_cannot_retarget_comparison(repo):
    work, env = repo
    base = env["HARNESS_BASE_SHA"]
    (work / "tracked").write_text("second")
    head = commit(repo)
    row = record(repo, "export", f"HARNESS_BASE_SHA={head}")
    check_evidence(row, head, base, ["tracked"])


def test_starting_head_and_post_command_worktree_from_subdirectory(repo):
    work, env = repo
    base = env["HARNESS_BASE_SHA"]
    (work / "gone").touch()
    head = commit(repo)
    sub = work / "nested"
    sub.mkdir()
    (work / "outside").touch()
    (work / "ignored.skip").touch()
    script = """set -e
    printf '%s\n' "$1"
    echo diagnostic >&2
    git checkout -q "$2"
    echo updated > ../tracked
    touch "$1"
    exit 23
    """
    row = record((sub, env), "bash", "-c", script, "_", "λ file", base,
                 code=23, output="λ file\ndiagnostic\n")
    assert git(repo, "rev-parse", "HEAD") == base
    check_evidence(row, head, base, ["nested/λ file", "outside", "tracked"])


def test_replacement_ref_does_not_hide_changes(repo):
    work, env = repo
    base = env["HARNESS_BASE_SHA"]
    (work / "tracked").unlink()
    head = commit(repo)
    git(repo, "replace", base, head)
    check_evidence(record(repo, "true"), head, base, ["tracked"])


def test_newline_filename_and_separate_files(repo):
    work, env = repo
    head = env["HARNESS_BASE_SHA"]
    single = work / "a\nb"
    single.touch()
    check_evidence(record(repo, "true"), head, head, ["a\nb"])
    single.unlink()
    (work / "b").touch()
    (work / "a").touch()
    check_evidence(record(repo, "true"), head, head, ["a", "b"])


def failed_comparison(workspace, head):
    work, env = workspace
    mapping = work.parent / "map.json"
    mapping.write_text('{"*":"sample"}')
    env["HARNESS_SURFACE_MAP"] = str(mapping)
    row = record(workspace, "bash", "-c", "echo ran; echo detail >&2; exit 17",
                 code=17, output="ran\ndetail\n", warning=True)
    check_evidence(row, head)


@pytest.mark.parametrize("kind", ["", "HEAD", "short", "upper", "tree", "f" * 40, "0" * 40])
def test_invalid_base(repo, kind):
    _, env = repo
    head = env["HARNESS_BASE_SHA"]
    env["HARNESS_BASE_SHA"] = {
        "short": head[:12], "upper": head.upper(), "tree": git(repo, "rev-parse", "HEAD^{tree}")
    }.get(kind, kind)
    failed_comparison(repo, head)


@pytest.mark.parametrize("operation", ["diff", "ls-files"])
def test_partial_git_results_are_discarded(repo, operation):
    work, env = repo
    (work / "tracked").write_text("changed")
    (work / "extra").touch()
    # The Git executable emits real paths, then reports an unsuccessful operation.
    binary = shlex.quote(shutil.which("git", path=env["PATH"]))
    shim = work.parent / "git"
    shim.write_text(f"""#!/bin/sh
for arg do
    if [ "$arg" = {operation} ]; then
        {binary} "$@"
        exit 9
    fi
done
exec {binary} "$@"
""")
    shim.chmod(0o700)
    env["PATH"] = str(work.parent) + os.pathsep + env["PATH"]
    failed_comparison(repo, env["HARNESS_BASE_SHA"])


def test_no_repository_without_base(workspace):
    check_evidence(record(workspace, "true"), "none")


def test_no_repository_with_base(workspace):
    workspace[1]["HARNESS_BASE_SHA"] = "a" * 40
    failed_comparison(workspace, "none")


class Text(str):
    def __deepcopy__(self, memo):
        raise AssertionError("freshness must not copy current fields")


class MappingSubclass(dict):
    pass


def observation(width=40):
    return dict(base="a" * width, head="b" * width, tested_tree="c" * width,
                command="make test", count=12, exit_code=0)


@pytest.mark.parametrize("width", [40, 64])
def test_exact_match_and_each_independent_difference(width):
    from harness.base_receipt import BaseReceipt, freshness

    saved = observation(width)
    current = BaseReceipt("a" * width, "b" * width, "c" * width, "make test", 12, 0)
    assert asdict(current) == saved
    assert freshness(saved, current) == "fresh"
    assert freshness(dict(reversed(list(saved.items()))), current) == "fresh"
    for key, value in observation(width).items():
        other = {"base": "d" * width, "head": "e" * width, "tested_tree": "f" * width,
                 "command": "make test ", "count": 0, "exit_code": 7}[key]
        assert freshness(saved, replace(current, **{key: other})) == "stale", key
        assert freshness({**saved, key: other}, current) == "stale", key
        assert saved[key] == value


@pytest.mark.parametrize("count,code", [(0, 0), (0, 1), (3, -1), (5, 256)])
def test_freshness_is_independent_of_success(count, code):
    from harness.base_receipt import BaseReceipt, freshness

    saved = dict(observation(), count=count, exit_code=code)
    assert freshness(saved, BaseReceipt(**saved)) == "fresh"


def test_unknown_for_wrong_record_shapes():
    from harness.base_receipt import BaseReceipt, freshness

    class Derived(BaseReceipt):
        pass

    saved = observation()
    current = BaseReceipt(**saved)
    for key in saved:
        partial = saved.copy()
        value = partial.pop(key)
        assert freshness(partial, current) == "unknown", key
        assert freshness({**partial, Text(key): value}, current) == "unknown", key
    for invalid in (None, [], current, MappingSubclass(saved), dict(saved, extra=1)):
        assert freshness(invalid, current) == "unknown"
    for invalid in (None, saved, Derived(**saved)):
        assert freshness(saved, invalid) == "unknown"


def test_invalid_values_on_either_side_override_valid_differences():
    from harness.base_receipt import BaseReceipt, freshness

    saved = observation()
    current = BaseReceipt(**saved)
    bad_ids = ["", "0" * 40, "A" * 40, "g" * 40, "a" * 39, "a" * 41,
               "a" * 63, "a" * 64, "a" * 65, "a" * 40 + "\n", 1]
    cases = dict(base=bad_ids, head=bad_ids, tested_tree=bad_ids,
                 command=["", " \t\n", 1], count=[-1, True, 12.0, "12"],
                 exit_code=[False, 0.0, "0"])
    for key, invalid in cases.items():
        values = [None, *invalid]
        if isinstance(saved[key], str):
            values.append(Text(saved[key]))
        for value in values:
            bad = {**saved, key: value}
            other = replace(current, **{key: value})
            assert freshness(bad, current) == "unknown", (key, value)
            assert freshness(saved, other) == "unknown", (key, value)
            assert freshness(bad, other) == "unknown", (key, value)
            changed = {"count": 2} if key != "count" else {"exit_code": 1}
            assert freshness(bad, replace(current, **changed)) == "unknown", (key, value)
            assert freshness({**saved, **changed}, other) == "unknown", (key, value)


def test_full_sha256_commit(workspace):
    work, env = workspace
    git(workspace, "init", "-q", "--object-format=sha256")
    (work / "tracked").touch()
    head = commit(workspace)
    assert len(head) == 64
    env["HARNESS_BASE_SHA"] = head
    (work / "tracked").write_text("updated")
    git(workspace, "add", "tracked")
    check_evidence(record(workspace, "true"), head, head, ["tracked"])
