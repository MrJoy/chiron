"""U-chiron-2741-1 regression for source scope after a move.

Under docs/REVIEW-SCAN.md (lines 393–399 and 419–431), one dependency
can have several occurrences and a move changes two addresses. Only the
head source determines whether a new or worsened row is visible.
"""

import json
import random
from argparse import Namespace
from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from stat import S_ISREG

import pytest

from factory_core.manifest import digest_bytes, digest_obj
from factory_runtime.cli import main
from factory_runtime.review_lenses import architecture, portfolio
from factory_runtime.review_objects import read_pair
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import ReviewScope
from tests.arch_scan_support import (
    blob_id,
    commit_all,
    init_repo,
    specifier_span,
    write_files,
    write_policy,
)

OLD, NEW = "a/card.ts", "b/card.ts"
TARGET = "b/note.ts"
ANCHOR = ".rule-review/rules/rail.json"
POLICY = {
    "schema": "factory-arch-policy/1",
    "revision": "r1",
    "rules": [{
        "id": "rail", "kind": "forbidden-dependency", "from": ["a/", "b/"], "to": [TARGET],
    }],
}
DIRECT = b'import "../b/note.ts";'
CARD = b'import "./note.ts";\n' + DIRECT


def pinned(root, before, after):
    repo = root / "store"
    init_repo(repo, home=root)
    policy, pin = write_policy(root / "policy.json", POLICY)
    write_files(repo, {
        ANCHOR: policy.read_bytes(), "a/note.ts": "// # Loop", TARGET: "// # Loop", **before,
    })
    base = commit_all(repo, "base", home=root)
    for path in before.keys() - after.keys():
        (repo / path).unlink()
    write_files(repo, after)
    head = commit_all(repo, "head", home=root)
    return Namespace(
        repo=repo, base=base, head=head, policy=policy, policy_sha256=pin,
        anchor_path=ANCHOR, anchor_blob=blob_id(repo, base, ANCHOR, home=root),
        anchor_sha256=pin,
    )


def tree_state(root):
    """Catch in-place edits and mode changes, including inside the Git store."""
    state = {}
    for path in (root, *root.rglob("*")):
        mode = path.lstat().st_mode
        state[path.relative_to(root)] = (mode, path.read_bytes() if S_ISREG(mode) else None)
    return state


def scan(pins, *args, refusal=None):
    root = pins.repo.parent
    before = tree_state(root)
    out, err = StringIO(), StringIO()
    # Include any relative output alongside the store and external policy in the write check.
    with chdir(root), redirect_stdout(out), redirect_stderr(err):
        code = main([
            *args,
            "--repo", str(pins.repo), "--base", pins.base, "--head", pins.head,
            "--policy", str(pins.policy), "--policy-sha256", pins.policy_sha256,
        ])
    assert tree_state(root) == before
    if refusal:
        assert code == 2
        assert out.getvalue() == ""
        assert len(err.getvalue().splitlines()) == 1
        assert f"({refusal})" in err.getvalue()
        return
    assert code == 0, err.getvalue()
    assert err.getvalue() == ""
    return json.loads(out.getvalue())


def review(pins, mode, paths, *, refusal=None):
    packet = scan(
        pins, "review-scan", "--mode", mode, "--repo-id", "layout",
        "--expect-merge-base", pins.base, "--anchor-path", pins.anchor_path,
        "--anchor-blob", pins.anchor_blob, "--anchor-sha256", pins.anchor_sha256,
        *[arg for path in paths for arg in ("--path", path)], refusal=refusal,
    )
    if refusal:
        return
    receipt = packet.pop("packet_digest")
    assert receipt == digest_obj(packet)
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["disposition"] == "report-only"
    assert packet["mode"] == mode
    subject = packet["subject"]
    assert subject["paths"] == sorted(paths)
    assert subject["base"] == subject["merge_base"] == pins.base
    assert subject["head"] == pins.head
    assert packet["policy"]["anchor"]["blob"] == pins.anchor_blob
    assert packet["policy"]["anchor"]["sha256"] == "sha256:" + pins.anchor_sha256
    assert packet["policy"]["sha256"] == "sha256:" + pins.policy_sha256
    return packet


def findings(arch):
    """Keep duplicates and show the path and counts on a scope mismatch."""
    assert isinstance(arch["findings"], list)
    assert type(arch["omitted_findings"]) is int
    assert all(isinstance(r["head_selected"], bool) for r in arch["findings"])
    rows = sorted(
        (
            r["head"]["source"]["path"], r["status"],
            r["base"]["count"], r["head"]["count"], r["head_selected"],
        )
        for r in arch["findings"]
    )
    return rows, arch["omitted_findings"]


def check_inventory(packet, paths, blob):
    changed = packet["inventory"]["changed"]
    assert changed["tree_entry_total"] == changed["total"] == 2
    assert changed["in_scope"] == len(paths)
    assert changed["counts"]["omitted"] == 2 - len(paths)
    assert changed["counts"]["proven-absent"] == int("a" in paths)
    assert changed["counts"]["observed"] == int("b" in paths)
    items = changed["paths"]["items"]
    assert changed["paths"]["count"] == 2
    assert changed["paths"]["digest"] == digest_obj(items)
    assert [(r["path"], r["change"], r["status"]) for r in items] == [
        (OLD, "deleted", "proven-absent" if "a" in paths else "omitted"),
        (NEW, "added", "observed" if "b" in paths else "omitted"),
    ]
    assert items[0]["base"]["blob"] == items[1]["head"]["blob"] == blob
    assert items[0]["head"] is items[1]["base"] is None
    coverage = packet["lenses"]["architecture"]["coverage"]
    assert coverage["changed_paths"] == 2
    assert coverage["selected_paths"] == 2 * len(paths)
    assert coverage["changed"] == changed["counts"]


def check_card(side, commit, path, blob, specs):
    assert side["commit"] == commit
    assert side["source"]["path"] == path
    assert side["source"]["blob"] == blob
    assert side["source"]["span_sha256"] == digest_bytes(CARD)
    assert side["target"]["path"] == TARGET
    assert side["count"] == len(side["occurrences"]) == len(specs)
    for occurrence, spec in zip(side["occurrences"], specs, strict=True):
        assert occurrence["path"] == path
        assert occurrence["blob"] == side["source"]["blob"]
        assert occurrence["span"] == specifier_span(CARD, spec)
        assert occurrence["span_sha256"] == digest_bytes(f'"{spec}"'.encode())


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
@pytest.mark.parametrize("paths", [("a",), ("b",), ("a", "b")], ids=["old", "head", "both"])
def test_worsened_move(tmp_path, mode, paths):
    """The old folder must neither admit the finding nor be needed to show it."""
    pins = pinned(tmp_path, {OLD: CARD}, {NEW: CARD})
    blob = blob_id(pins.repo, pins.base, OLD, home=tmp_path)
    full = scan(pins, "arch-scan")
    assert full["schema"] == "factory-arch-scan/1"
    native, = full["differential"]
    assert native["identity"]["source_path"] == NEW
    assert native["renamed_from"] == OLD
    assert native["status"] == "worsened"
    assert (native["base_occurrences"], native["head_occurrences"]) == (1, 2)

    packet = review(pins, mode, paths)
    check_inventory(packet, paths, blob)
    arch = packet["lenses"]["architecture"]
    assert arch["native"]["schema"] == full["schema"]
    assert arch["native"]["digest"] == digest_obj(full)
    assert arch["history"] == arch["uncertain"] == []
    if mode == "portfolio":
        assert packet["candidates"] == []
    if "b" not in paths:
        assert findings(arch) == ([], 1)
        return
    assert findings(arch) == ([(NEW, "worsened", 1, 2, True)], 0)
    row, = arch["findings"]
    assert row["rule_id"] == "rail" and row["edge_kind"] == "import"
    assert row["rule_digest"] == packet["policy"]["rules"][0]["rule_digest"]
    # Only the second import targets b/note.ts before the move. Both do afterwards.
    check_card(row["base"], pins.base, OLD, blob, ["../b/note.ts"])
    check_card(row["head"], pins.head, NEW, blob, ["./note.ts", "../b/note.ts"])


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
def test_new_sources(tmp_path, mode):
    """A move can introduce a new match. Exclude it once even with two occurrences."""
    # Both imports were allowed in a/. Only after the move do they target b/note.ts.
    local = b'import "./note.ts";\nimport "./note.ts";'
    pins = pinned(tmp_path, {OLD: local}, {"a/fresh.ts": DIRECT, NEW: local})
    for folder, source, count in [("a", "a/fresh.ts", 1), ("b", NEW, 2)]:
        packet = review(pins, mode, (folder,))
        arch = packet["lenses"]["architecture"]
        assert findings(arch) == ([(source, "new", 0, count, True)], 1)
        assert arch["history"] == arch["uncertain"] == []
        if mode == "portfolio":
            assert packet["candidates"] == []


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
def test_inherited_move(tmp_path, mode):
    """History follows either end, but an unselected destination cannot enter the queue."""
    pins = pinned(tmp_path, {OLD: DIRECT}, {NEW: DIRECT})
    for folder in ("a", "b"):
        packet = review(pins, mode, (folder,))
        arch = packet["lenses"]["architecture"]
        assert arch["findings"] == arch["uncertain"] == []
        assert arch["omitted_findings"] == 0
        row, = arch["history"]
        assert row["status"] == "inherited"
        assert row["head_selected"] is (folder == "b")
        assert row["base"]["source"]["path"] == OLD
        assert row["head"]["source"]["path"] == NEW
        assert row["base"]["count"] == row["head"]["count"] == 1
        if mode == "portfolio":
            candidates = [r["evidence_id"] for r in packet["candidates"]]
            assert candidates == ([row["id"]] if folder == "b" else [])


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
@pytest.mark.parametrize(("extra", "native_status", "reason"), [
    (b'import "./local.ts";', "coverage_lost", "unresolved-dependency"),
    (b"const load = require;", "worsened", "parse-uncertain"),
], ids=["missing-local", "loader-alias"])
def test_exact_move_with_uncertain_base(tmp_path, mode, extra, native_status, reason):
    """Selecting only the old path must retain uncertainty even for a native increase."""
    # The local import resolves only in b/. A loader alias leaves the literal counts
    # intact but prevents the review from treating the base count as complete.
    card = CARD + b"\n" + extra
    shared = {"b/local.ts": "// local"}
    pins = pinned(tmp_path, {OLD: card, **shared}, {NEW: card, **shared})
    blob = blob_id(pins.repo, pins.base, OLD, home=tmp_path)
    full = scan(pins, "arch-scan")
    native, = full["differential"]
    assert native["renamed_from"] == OLD
    assert native["identity"]["source_path"] == NEW
    assert native["status"] == native_status

    packet = review(pins, mode, (OLD,))
    arch = packet["lenses"]["architecture"]
    assert arch["native"]["digest"] == digest_obj(full)
    assert arch["coverage"]["base"][reason] == 1
    assert arch["coverage"]["changed"]["omitted"] == 1
    assert findings(arch) == ([], 0)
    assert arch["history"] == []
    row, = arch["uncertain"]
    assert row["status"] == "unknown" and row["reason"] == reason
    assert row["rule_id"] == "rail" and row["coverage"] == "unknown"
    assert row["head_selected"] is False
    assert row["base"]["source"]["path"] == OLD
    assert row["head"]["source"]["path"] == NEW
    assert row["base"]["source"]["blob"] == row["head"]["source"]["blob"] == blob
    assert (row["base"]["count"], row["head"]["count"]) == (1, 2)
    if mode == "portfolio":
        assert packet["candidates"] == []


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
def test_edited_move(tmp_path, mode):
    """Without identical bytes the two possible endpoints must remain uncertain."""
    pins = pinned(tmp_path, {OLD: DIRECT}, {NEW: DIRECT + b"\n// changed"})
    for paths in (("a",), ("a", "b")):
        packet = review(pins, mode, paths)
        arch = packet["lenses"]["architecture"]
        assert arch["findings"] == arch["history"] == []
        assert arch["omitted_findings"] == 2 - len(paths)
        evidence = []
        for row in arch["uncertain"]:
            assert row["status"] == "unknown" and row["reason"] == "rename-ambiguous"
            assert row["rule_id"] == "rail"
            assert row["base"]["count"] + row["head"]["count"] == 1
            for side in ("base", "head"):
                assert row[side]["count"] == len(row[side]["occurrences"])
                evidence.extend((side, occ["path"]) for occ in row[side]["occurrences"])
        expected = [("base", OLD), ("head", NEW)] if "b" in paths else [("base", OLD)]
        assert sorted(evidence) == expected
        if mode == "portfolio":
            assert packet["candidates"] == []


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
@pytest.mark.parametrize("refusal", ["anchor-mismatch", "policy-digest-mismatch"])
def test_mismatched_pin(tmp_path, mode, refusal):
    """Filtering out every finding must never bypass either independent pin."""
    pins = pinned(tmp_path, {OLD: CARD}, {NEW: CARD})
    if refusal == "anchor-mismatch":
        pins.anchor_sha256 = "0" * 64
    else:
        # Valid and semantically identical JSON still fails its original byte pin.
        pins.policy.write_bytes(pins.policy.read_bytes() + b"\n")
    review(pins, mode, ("a",), refusal=refusal)


@pytest.fixture(scope="module")
def layout(tmp_path_factory):
    """Read Git once. Each reopen gets independent copies of the pinned snapshots."""
    tile = CARD + b"\n" + DIRECT
    pins = pinned(tmp_path_factory.mktemp("layout"), {OLD: CARD, "a/tile.ts": tile}, {
        NEW: CARD, "b/tile.ts": tile, "a/fresh.ts": DIRECT, "b/fresh.ts": DIRECT,
    })
    full = scan(pins, "arch-scan")
    _, base, head = read_pair(pins.repo, pins.base, pins.base, pins.head)
    authority = Authority.read(pins.repo, pins, base)

    def reopen(paths):
        return ReviewScope.read(paths, deepcopy(base), deepcopy(head)), deepcopy(authority)

    return pins.base, digest_obj(full), reopen


def scope_actions(seed):
    """Guarantee retries and all three selections, then mix exact and overlapping roots."""
    rng = random.Random(seed)
    actions = [
        ("a",), ("b",), ("a", "b"), (OLD,), (NEW,), (TARGET,),
        ("a", NEW), ("b", NEW), "read", "reopen",
    ] * 4
    roots = ["a", "b", OLD, NEW, TARGET, "a/tile.ts", "b/tile.ts", "a/fresh.ts", "b/fresh.ts"]
    while len(actions) < 50:
        actions.append(tuple(sorted(rng.sample(roots, rng.randint(1, 4)))))
    rng.shuffle(actions)
    return actions


@pytest.mark.parametrize("seed", range(10))
def test_scope_sequence(layout, seed):
    """Catch stale selections, double-counted occurrences and filtering by target."""
    base, native_digest, reopen = layout
    # Both moves gain one local match. Each addition starts with one direct match.
    rows = [
        (NEW, "worsened", 1, 2, True), ("b/tile.ts", "worsened", 2, 3, True),
        ("a/fresh.ts", "new", 0, 1, True), ("b/fresh.ts", "new", 0, 1, True),
    ]
    paths = ("a", "b")
    scope, authority = reopen(paths)
    prior = digest_obj(architecture(base, scope, authority))
    actual, expected = [], []
    for step, action in enumerate(scope_actions(seed)):
        if isinstance(action, tuple):
            paths = action
        if action != "read":
            scope, authority = reopen(paths)
        arch = architecture(base, scope, authority)
        current = digest_obj(arch)
        if action in ("read", "reopen"):
            assert current == prior, (seed, step, action)
        prior = current
        assert arch["native"]["digest"] == native_digest
        assert arch["history"] == arch["uncertain"] == []
        visible = sorted(r for r in rows if r[0] in paths or r[0].split("/")[0] in paths)
        actual.append((paths, findings(arch)))
        expected.append((paths, (visible, len(rows) - len(visible))))
        # With no other leads, new and worsened rows alone must leave the queue empty.
        assert portfolio(arch, {"leads": []}, {"status": "not-run"}) == []
    assert actual == expected
