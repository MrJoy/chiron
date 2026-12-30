"""A default binding rename cannot remove an import from layer evidence."""

import random
from hashlib import sha256

import pytest

from factory_core.arch_layers import (
    compare_layers,
    compile_layer_policy,
    parse_layer_declaration,
    scan_layers,
)

LIGHT = "stage/light.ts"
RISE = "sheet/rise.ts"
FALL = "sheet/fall.ts"
SPEC = b'"../stage/light.ts"'
EXACT = "outward_exact_rule_match"
FILES = {
    LIGHT: b"export default 1; export const glow = 2;",
    RISE: b"import cue, { glow } from " + SPEC + b";",
    FALL: b"import { glow } from " + SPEC + b";",
    "sheet/pause.ts": b"export {};",
}


@pytest.fixture
def policy():
    raw = b"""{"schema":"factory-layer-direction/1","revision":"r1","layers":[
        {"id":"outer","paths":["stage/"]},{"id":"inner","paths":["sheet/"]}]}"""
    return compile_layer_policy(parse_layer_declaration(raw, sha256(raw).hexdigest()))


def report(files, policy, revision):
    inventory = {path: sha256(data).hexdigest()[:40] for path, data in files.items()}
    entries = {path: (oid, len(files[path])) for path, oid in inventory.items()}
    blobs = {oid: files[path] for path, oid in inventory.items()}
    tree = sha256(repr(sorted(inventory.items())).encode()).hexdigest()[:40]
    result = scan_layers(revision * 40, tree, entries, blobs.items(), policy)
    return result, inventory


def check_edges(result, files):
    coverage = result["layer_coverage"]
    rows = coverage["files"]
    assert sorted(row["path"] for row in rows) == sorted(files)
    parents = {RISE, FALL}.intersection(files)
    status = EXACT if LIGHT in files else "unresolved"
    counts = coverage["edge_counts"]
    assert counts[status] == sum(counts.values()) == len(parents)
    assert coverage["file_counts"]["declared"] == len(files)
    for row in rows:
        path = row["path"]
        if path not in parents:
            assert row["edges"] == []
            continue
        (edge,) = row["edges"]
        assert edge["kind"] == "import"
        assert edge["status"] == status
        assert edge["target"] == ("path:" + LIGHT if LIGHT in files else None)
        assert edge["source_layer"] == "inner"
        assert edge["target_layer"] == ("outer" if LIGHT in files else None)
        span = edge["span"]
        assert files[path][span["start_byte"] : span["end_byte"]] == SPEC


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize(
    "clause", [b"cue, { glow }", b"type, { glow }", b"type { glow }", b"type /*x*/, * as lights"]
)
def test_import_survives_with_or_without_target(policy, present, clause):
    files = {RISE: b"import " + clause + b" from " + SPEC + b";"}
    if present:
        files[LIGHT] = FILES[LIGHT]
    check_edges(report(files, policy, "a")[0], files)


def check_rename(files, policy):
    base, before = report(files, policy, "a")
    renamed = {**files, RISE: files[RISE].replace(b"cue", b"type")}
    head, after = report(renamed, policy, "b")
    check_edges(base, files)
    check_edges(head, renamed)
    diff = compare_layers(base, head, {"base": before, "head": after}, policy)
    assert sorted(
        (
            row["identity"]["source_path"],
            row["identity"]["target"],
            row["status"],
            row["base_occurrences"],
            row["head_occurrences"],
        )
        for row in diff["differential"]
    ) == [(path, "path:" + LIGHT, "inherited", 1, 1) for path in (FALL, RISE)]
    return diff


@pytest.mark.parametrize("seed", range(10))
def test_staging_order_preserves_both_occurrences(policy, seed):
    rng = random.Random(seed)
    batch = check_rename(FILES, policy)
    staged = {}
    for step in range(50):
        if len(staged) == len(FILES):
            staged.clear()
        path = rng.choice(sorted(FILES.keys() - staged.keys()))
        staged[path] = FILES[path]
        if len(staged) == len(FILES):
            assert check_rename(staged, policy) == batch, step
        else:
            check_edges(report(staged, policy, "a")[0], staged)
