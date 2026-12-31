"""U-chiron-2778-1 regression, from docs/REVIEW-SCAN.md 146–161 and 419–455.

The edit history tells us which callers traded arguments. The fixture bytes,
independently of that history, determine the inventory and all three witnesses.
"""

import json
import os
import random
import subprocess
import sys
from collections import Counter
from contextlib import chdir
from dataclasses import dataclass
from hashlib import sha1, sha256

import pytest

from factory_runtime.cli import main
from tests.arch_scan_support import (
    REPO_ROOT,
    default_policy_obj,
    git_text,
    init_repo,
    run_git,
    write_policy,
)

ARCH = ".rule-review/rules/arch.json"
CALLS = ".rule-review/rules/calls.json"
SPARE = "pages/spare/phase.ts"
IMPORT = b'import { mark } from "moon"'
RULE = {
    "id": "phase", "kind": "direct-foreign-mutation", "from": ["pages/"],
    "module": "moon", "export": "mark", "arity": 1, "owner": "press",
}
POLICY = {
    "schema": "factory-mutation-policy/1", "revision": "r1",
    "owners": [{"prefix": "pages/", "owner": "dial"}], "rules": [RULE],
}


@dataclass(frozen=True)
class Edition:
    commit: str
    tree: str
    files: dict[str, bytes]


def pages(east, west, west_lf=False, *, folder="pages", gap=b""):
    prefix = IMPORT + b";\n" + gap
    return {
        f"{folder}/east/phase.ts": prefix + f'mark("{east}");\n'.encode(),
        f"{folder}/west/phase.ts": prefix + f'mark("{west}");'.encode() + b"\n" * west_lf,
    }


def blob(data):
    return sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def object_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def editions(repo, anchors, before, after):
    # Import both trees at once to keep 500 actions cheap. Git's data length
    # excludes the command separator, preserving a missing final LF exactly.
    init_repo(repo, home=repo.parent, bare=True)
    before = {**before, SPARE: b"export {};"}
    after = {**after, SPARE: b"export {};"}
    stream = bytearray()
    for files in (anchors | before, after):
        stream += (
            b"commit refs/heads/main\n"
            b"committer fixture <pages@paper.invalid> 1000000000 +0000\n"
            b"data 5\nphase\n"
        )
        for path, data in files.items():
            stream += f"M 100644 inline {path}\ndata {len(data)}\n".encode() + data + b"\n"
        stream += b"\n"
    run_git(repo, ["fast-import", "--quiet"], home=repo.parent, input_bytes=bytes(stream))
    log = git_text(repo, ["log", "--reverse", "--format=%H %T", "main"], home=repo.parent)
    old, new = log.splitlines()
    return Edition(*old.split(), before), Edition(*new.split(), after)


def pinned_pair(root, before, after):
    repo = root / "store"
    arch, arch_pin = write_policy(root / "arch.json", default_policy_obj())
    calls, call_pin = write_policy(root / "calls.json", POLICY)
    anchors = {ARCH: arch.read_bytes(), CALLS: calls.read_bytes()}
    base, head = editions(repo, anchors, before, after)
    args = [
        "review-scan", "--repo", str(repo), "--repo-id", "paper", "--path", "pages",
        "--base", base.commit, "--expect-merge-base", base.commit,
        "--policy", str(arch), "--policy-sha256", arch_pin,
        "--anchor-path", ARCH, "--anchor-blob", blob(anchors[ARCH]),
        "--anchor-sha256", arch_pin,
        "--mutation-policy", str(calls), "--mutation-policy-sha256", call_pin,
        "--mutation-anchor-path", CALLS, "--mutation-anchor-blob", blob(anchors[CALLS]),
        "--mutation-anchor-sha256", call_pin,
    ]
    return args, base, head


def invoke(root, args, head, mode, capfd=None):
    argv = [*args, "--head", head.commit, "--mode", mode]
    before = set(root.rglob("*"))
    if capfd is None:
        result = subprocess.run(
            [sys.executable, "-BPs", "-m", "factory_runtime.cli", *argv],
            env={"PATH": os.environ["PATH"], "HOME": str(root), "PYTHONPATH": str(REPO_ROOT)},
            cwd=root, capture_output=True, text=True, timeout=10, check=False,
        )
        code, out, err = result.returncode, result.stdout, result.stderr
    else:
        # Reuse the public entry point for sequences so stale process state is observable.
        with chdir(root):
            code = main(argv)
        out, err = capfd.readouterr()
    assert set(root.rglob("*")) == before
    return code, out, err


def scan(root, args, base, head, mode, capfd=None):
    code, out, err = invoke(root, args, head, mode, capfd)
    assert code == 0, err
    assert err == ""
    packet = json.loads(out)
    pin = packet.pop("packet_digest")
    assert pin == object_digest(packet)
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == mode
    assert packet["disposition"] == "report-only"
    subject = packet["subject"]
    assert subject["repo_id"] == "paper" and subject["paths"] == ["pages"]
    assert subject["base"] == subject["merge_base"] == base.commit
    assert subject["head"] == head.commit
    assert subject["base_tree"] == subject["merge_base_tree"] == base.tree
    assert subject["head_tree"] == head.tree
    return packet


def source(data):
    return {
        "status": "present", "mode": "100644", "blob": blob(data),
        "bytes": len(data), "sha256": digest(data),
    }


def check_inventory(packet, base, head):
    sources = packet["inventory"]["sources"]
    assert sources["count"] == len(base.files)
    assert sources["items"] == [
        {"path": path, "base": source(base.files[path]), "head": source(head.files[path])}
        for path in sorted(base.files)
    ]
    modified = sorted(p for p in base.files if base.files[p] != head.files[p])
    changed = packet["inventory"]["changed"]
    assert changed["total"] == changed["tree_entry_total"] == changed["in_scope"] == len(modified)
    assert changed["counts"]["observed"] == sum(changed["counts"].values()) == len(modified)
    assert changed["paths"]["count"] == len(modified)
    assert changed["paths"]["items"] == [
        {
            "path": path, "change": "modified", "status": "observed",
            "base": {"mode": "100644", "blob": blob(base.files[path])},
            "head": {"mode": "100644", "blob": blob(head.files[path])},
        }
        for path in modified
    ]
    coverage = packet["lenses"]["runtime_write_authority"]["coverage"]
    assert coverage["selected_paths"] == coverage["supported_paths"] == len(base.files)
    assert coverage["changed_paths"] == coverage["supported_changed_paths"] == len(modified)
    for side, paths in (("base", base.files), ("head", head.files), ("changed", modified)):
        counts = coverage[side]
        assert counts["observed"] == sum(counts.values()) == len(paths)
    assert coverage["gaps"]["count"] == 0


def check_side(side, edition, path):
    data = edition.files[path]
    assert side["commit"] == edition.commit and side["tree"] == edition.tree
    assert side["source"] == {"path": path, **source(data)}
    assert type(side["count"]) is int and side["count"] == 1
    occurrence, = side["occurrences"]
    assert occurrence["violation"] is True and occurrence["reason"] == "foreign-owner"
    # Each fixture ends in exactly one call. The semicolons belong to neither span.
    call = data.splitlines()[-1].removesuffix(b";")
    for name, token in (("declaration", IMPORT), ("binding", b"mark"), ("call", call)):
        start = data.index(token)
        line = data[:start].count(b"\n") + 1
        witness = occurrence[name]
        assert witness["path"] == path and witness["blob"] == blob(data)
        assert witness["span"] == {
            "start_byte": start, "end_byte": start + len(token), "line": line, "end_line": line,
        }
        assert witness["span_sha256"] == digest(token)


def check_evidence(packet, base, head):
    check_inventory(packet, base, head)
    lens = packet["lenses"]["runtime_write_authority"]
    assert lens["schema"] == "factory-mutation-scan/1"
    policy = lens["policy"]
    assert policy["schema"] == "factory-mutation-policy/1"
    assert policy["anchor"]["commit"] == base.commit and policy["anchor"]["tree"] == base.tree
    assert policy["projection_digest"] == object_digest(POLICY)
    assert policy["scope_digest"] == object_digest({"repo_id": "paper", "paths": ["pages"]})
    assert lens["runtime_behavior"] == "not-run"
    assert lens["findings"] == lens["non_violations"] == []
    callers = base.files.keys() - {SPARE}
    rows = lens["history"] + lens["uncertain"]
    assert sorted(row["base"]["source"]["path"] for row in rows) == sorted(callers)
    assert len({row["id"] for row in rows}) == len(callers)
    authority = object_digest(policy)
    for row in rows:
        path = row["base"]["source"]["path"]
        assert row["rule_id"] == "phase" and row["kind"] == "direct-foreign-mutation"
        assert row["source_owner"] == "dial" and row["owner"] == "press"
        assert row["rule_digest"] == object_digest(RULE)
        assert row["policy_digest"] == policy["projection_digest"]
        assert row["authority_digest"] == authority
        check_side(row["base"], base, path)
        check_side(row["head"], head, path)


def check_classifications(packet, base, exchanged):
    lens = packet["lenses"]["runtime_write_authority"]
    portfolio = packet["mode"] == "portfolio"
    retained = base.files.keys() - {SPARE} - exchanged
    expected = dict.fromkeys(retained, ("history", "inherited", "bounded", int(portfolio)))
    expected.update(dict.fromkeys(exchanged, ("uncertain", "unknown", "unknown", 0)))
    candidates = packet["candidates"] if portfolio else packet.get("candidates", [])
    assert isinstance(candidates, list)
    references = Counter(c["evidence_id"] for c in candidates)
    # Compare by verified caller path. A correct queue length can still conceal
    # a candidate for the wrong sibling or two references to a single caller.
    actual = {}
    for section in ("history", "uncertain"):
        for row in lens[section]:
            path = row["base"]["source"]["path"]
            count = references.pop(row["id"], 0)
            actual[path] = (section, row["status"], row["coverage"], count)
    assert actual == expected
    assert not references, "candidate without a caller"
    assert lens["status"] == ("partial" if exchanged else "bounded")
    for candidate in candidates:
        assert candidate["rule_id"] == "phase" and candidate["owner"] == "press"
        assert candidate["coverage"] == "bounded" and candidate["recurrence"] == 1


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
@pytest.mark.parametrize("west_lf", [False, True], ids=["no-west-lf", "west-lf"])
def test_exchange_with_equal_counts(tmp_path, mode, west_lf):
    """Whole-file matching misses the exchange when only east ends in LF."""
    before = pages("new", "full", west_lf)
    after = pages("full", "new", west_lf)
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode)
    check_evidence(packet, base, head)
    check_classifications(packet, base, set(before))


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_unchanged_calls_across_editions(tmp_path, capfd, mode):
    """Neither new file bytes nor revisiting an older pin may displace an unchanged call."""
    before = pages("new", "full")
    after = pages("new", "full", True, gap='const cue = "é";\n'.encode())
    args, base, head = pinned_pair(tmp_path, before, after)
    original = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(original, base, base)
    check_classifications(original, base, set())
    later = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(later, base, head)
    check_classifications(later, base, set())
    assert scan(tmp_path, args, base, base, mode, capfd) == original


def phase_editions(seed):
    rng = random.Random(seed)
    actions = ["exchange", "retain", "west-lf", "shift", "shift-exchange"] * 10
    rng.shuffle(actions)
    before, after, exchanged = {}, {}, set()
    east, west = ("new", "full") if seed % 2 == 0 else ("wax", "dim")
    west_lf = False
    gap = b""
    # Batch every transition in one pair of trees. Distinct literal prefixes keep
    # each edition identifiable, so a later reversal cannot erase an earlier swap.
    for step, action in enumerate(actions):
        folder = f"pages/edition-{step:02}"
        prefix = f"{step}-"
        old = pages(prefix + east, prefix + west, west_lf, folder=folder, gap=gap)
        before.update(old)
        if action in ("exchange", "shift-exchange"):
            exchanged.update(old)
            east, west = west, east
        if action in ("shift", "shift-exchange"):
            gap = b"" if gap else "// é\n".encode()
        if action == "west-lf":
            west_lf = not west_lf
        after.update(pages(prefix + east, prefix + west, west_lf, folder=folder, gap=gap))
    return before, after, exchanged


@pytest.mark.parametrize("seed", range(10))
def test_phase_orders(tmp_path, capfd, seed):
    """An exchange must affect just its two callers, even among same-name siblings."""
    before, after, exchanged = phase_editions(seed)
    args, base, head = pinned_pair(tmp_path, before, after)
    mode, other = ("pr", "portfolio") if seed % 2 else ("portfolio", "pr")
    first = scan(tmp_path, args, base, head, mode, capfd)
    # Re-read the original edition between modes. None of the later exchanges
    # should follow the very same paths back into this comparison.
    earlier = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(earlier, base, base)
    check_classifications(earlier, base, set())
    second = scan(tmp_path, args, base, head, other, capfd)
    assert first["lenses"]["runtime_write_authority"] == second["lenses"]["runtime_write_authority"]
    for packet in (first, second):
        check_evidence(packet, base, head)
    for packet in (first, second):
        check_classifications(packet, base, exchanged)


@pytest.mark.parametrize(("option", "other"), [
    ("--expect-merge-base", "--head"),
    ("--policy-sha256", "--mutation-policy-sha256"),
    ("--mutation-policy-sha256", "--policy-sha256"),
    ("--mutation-anchor-blob", "--anchor-blob"),
])
def test_invalid_pin_refuses_without_a_report(tmp_path, option, other):
    """A valid pin for the wrong revision or policy must not yield even a partial report."""
    args, _, head = pinned_pair(tmp_path, pages("new", "full"), pages("full", "new"))
    args[args.index(option) + 1] = head.commit if other == "--head" else args[args.index(other) + 1]
    code, out, err = invoke(tmp_path, args, head, "portfolio")
    assert code == 2
    assert out == ""
    assert err.strip() and "review-scan" in err
