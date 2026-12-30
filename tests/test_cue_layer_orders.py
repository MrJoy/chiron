"""Regression U-chiron-1392-1, docs/ARCH-LAYER-SCAN.md lines 23–36.

Each sheet importer contributes one lexical occurrence. Only the presence
of the stage file decides whether that occurrence resolves exactly.
"""

import random

import pytest

from factory_core.arch_lexer import edges, literal_edges_complete
from tests.arch_scan_support import specifier_span
from tests.test_independent_arch_layers import comparison, compiled, oid, snapshot

LIGHT = "stage/light.ts"
RISE = "sheet/rise.ts"
FALL = "sheet/fall.ts"
PAUSE = "sheet/pause.ts"
SPEC = "../stage/light.ts"
LEAF = b"export default 1; export const glow = 2;\n"
EXACT = "outward_exact_rule_match"


@pytest.fixture
def policy():
    return compiled({
        "schema": "factory-layer-direction/1",
        "revision": "r1",
        "layers": [
            {"id": "stage", "paths": ["stage/"]},
            {"id": "sheet", "paths": ["sheet/"]},
        ],
    })


def source(clause):
    return f'import {clause} from "{SPEC}";\n'.encode()


def inventory(binding):
    return {
        LIGHT: LEAF,
        RISE: source(binding + ", { glow }"),
        FALL: source("{ glow }"),
        PAUSE: b"export const rest = 0;\n",
    }


def check_report(files, policy):
    coverage = snapshot("fixture", files, policy)["layer_coverage"]
    rows = coverage["files"]
    assert sorted(row["path"] for row in rows) == sorted(files)
    assert coverage["file_counts"]["declared"] == len(files)
    parents = files.keys() & {RISE, FALL}
    present = LIGHT in files
    counts = coverage["edge_counts"]
    assert counts[EXACT] == (len(parents) if present else 0)
    assert counts["unresolved"] == (0 if present else len(parents))
    for row in rows:
        path = row["path"]
        assert row["blob"] == oid(files[path])
        if path not in parents:
            assert row["edges"] == []
            continue
        assert row["edges"] == [{
            "kind": "import",
            "span": specifier_span(files[path], SPEC),
            "source_layer": "sheet",
            "target": "path:" + LIGHT if present else None,
            "target_blob": oid(LEAF) if present else None,
            "target_layer": "stage" if present else None,
            "resolution": "exact-relative-tree-path" if present else "unresolved",
            "status": EXACT if present else "unresolved",
            "rule_id": "layer-direction:sheet:stage" if present else None,
        }]
    return {row["path"]: row["edges"] for row in rows}


@pytest.mark.parametrize("binding", ["cue", "type"])
@pytest.mark.parametrize("present", [True, False], ids=["exact", "missing"])
def test_combined_import_never_loses_its_observation(policy, binding, present):
    files = {RISE: source(binding + ", { glow }")}
    if present:
        files[LIGHT] = LEAF
    check_report(files, policy)


@pytest.mark.parametrize(
    "clause",
    [
        "cue, * as lamps",
        "type, { glow }",
        "type, * as lamps",
        "type { glow }",
        "type Lamp",
        "type * as lamps",
        "type",
    ],
)
def test_combined_and_type_only_imports_keep_the_quoted_span(policy, clause):
    data = source(clause)
    check_report({RISE: data, LIGHT: LEAF}, policy)
    span = specifier_span(data, SPEC)
    assert list(edges(data, tsx=False)) == [("import", SPEC, span)]
    assert literal_edges_complete(data, tsx=False, specifiers={span["start_byte"]: SPEC})


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_missing_clause_after_comma_cannot_claim_lexical_coverage(binding):
    data = source(binding + ",")
    assert list(edges(data, tsx=False)) == []
    assert not literal_edges_complete(data, tsx=False, specifiers={})


def check_inherited(before, after, policy):
    result = comparison(before, after, policy)
    assert sorted(
        (row["identity"]["source_path"], row["identity"]["target"],
         row["identity"]["edge_kind"], row["status"],
         row["base_occurrences"], row["head_occurrences"])
        for row in result["differential"]
    ) == [
        (path, "path:" + LIGHT, "import", "inherited", 1, 1)
        for path in (FALL, RISE)
    ]


def test_binding_rename_cannot_resolve_either_parent(policy):
    check_inherited(inventory("cue"), inventory("type"), policy)


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_four_files_count_both_importing_parents(policy, binding):
    check_report(inventory(binding), policy)


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_same_target_in_one_parent_keeps_both_occurrences(policy, binding):
    # A surviving ordinary import could hide the dropped combined import.
    ordinary = source("{ glow as spark }")
    before = {LIGHT: LEAF, RISE: ordinary + source("cue, { glow }")}
    data = ordinary + source(binding + ", { glow }")
    after = {LIGHT: LEAF, RISE: data}
    spans = [specifier_span(data, SPEC, occurrence=i) for i in range(2)]
    assert list(edges(data, tsx=False)) == [("import", SPEC, span) for span in spans]
    (relationship,) = comparison(before, after, policy)["differential"]
    assert relationship["identity"]["source_path"] == RISE
    assert relationship["identity"]["target"] == "path:" + LIGHT
    assert relationship["identity"]["edge_kind"] == "import"
    assert relationship["status"] == "inherited"
    assert relationship["base_occurrences"] == relationship["head_occurrences"] == 2


@pytest.mark.parametrize("seed", range(10))
def test_staging_order_cannot_drop_or_duplicate_a_parent(seed, policy):
    rng = random.Random(seed)
    batch = inventory("type")
    staged = {}
    # Exercise removals, repeated writes and reordering. Finish with one
    # write per path so every history ends at the independent batch fixture.
    actions = [(rng.choice(list(batch)), rng.choice([True, False])) for _ in range(46)]
    actions.extend((path, True) for path in rng.sample(list(batch), 4))
    for path, write in actions:
        if write:
            staged[path] = batch[path]
        else:
            staged.pop(path, None)
        if staged:
            check_report(staged, policy)
    assert staged == batch
    assert check_report(staged, policy) == check_report(batch, policy)
    check_inherited(batch, staged, policy)
