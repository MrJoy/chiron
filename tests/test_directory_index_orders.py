"""U-chiron-1741-1: preserve source evidence across spelling and inventory changes."""

import hashlib
import json
import random

import pytest

from factory_core.arch_diff import compare
from factory_core.arch_layers import (
    compare_layers,
    compile_layer_policy,
    parse_layer_declaration,
    scan_layers,
)
from factory_core.arch_policy import parse_policy
from factory_core.arch_scan import scan

PARENTS = ["drop.ts", "lift.ts"]
TARGET = "path:index.ts"


def policies():
    rule = {
        "id": "effects",
        "kind": "forbidden-dependency",
        "from": PARENTS,
        "to": ["index.ts"],
    }
    raw = json.dumps({
        "schema": "factory-arch-policy/2",
        "revision": "1",
        "rules": [rule],
        "functional_core": {"rule_id": "effects", "shell": ["pause.ts"]},
    }).encode()
    policy = dict(parse_policy(raw), sha256=hashlib.sha256(raw).hexdigest())
    layers = json.dumps({
        "schema": "factory-layer-direction/1",
        "revision": "1",
        "layers": [
            {"id": "effects", "paths": ["index.ts", "pause.ts"]},
            {"id": "core", "paths": PARENTS},
        ],
    }).encode()
    declaration = parse_layer_declaration(layers, hashlib.sha256(layers).hexdigest())
    return policy, compile_layer_policy(declaration)


def reports(spec, present, rng):
    policy, compiled = policies()
    inventories, scans, layers = {}, {}, {}
    for label, ref in [("base", "./index.ts"), ("head", spec)]:
        files = {
            "drop.ts": b'import "./index.ts";\n',
            "lift.ts": f'import "{ref}";\n'.encode(),
            "pause.ts": b"// isolated\n",
        }
        if present:
            files["index.ts"] = b"// effect\n"
        paths = list(files)
        rng.shuffle(paths)
        inventory = {p: hashlib.sha1(files[p]).hexdigest() for p in paths}
        inventories[label] = inventory
        entries = {p: (oid, len(files[p])) for p, oid in inventory.items()}
        blobs = list({oid: files[p] for p, oid in inventory.items()}.items())
        rng.shuffle(blobs)
        tree = hashlib.sha1(json.dumps(inventory, sort_keys=True).encode()).hexdigest()
        commit = hashlib.sha1((label + tree).encode()).hexdigest()
        scans[label] = scan(commit, tree, entries, blobs, policy)
        layers[label] = scan_layers(commit, tree, entries, blobs, compiled)
    standalone = compare(scans, inventories, policy["rules"], False)
    layered = compare_layers(layers["base"], layers["head"], inventories, compiled)
    return scans["head"], standalone, layered


def edges(view):
    return [(row["path"], edge) for row in view["files"] for edge in row["edges"]]


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("spec", [".", "./", "././", "./index", "./index.ts"])
def test_inherited_parents(seed, spec):
    """Reject a lost parent, a package substitution or an exact directory observation."""
    rng = random.Random(seed)
    head, standalone, layered = reports(spec, True, rng)
    assert reports(spec, True, rng) == (head, standalone, layered)
    for report in (standalone, layered):
        assert report["summary"]["inherited"] == sum(report["summary"].values()) == 2
        assert [
            (r["identity"]["source_path"], r["identity"]["target"], r["status"],
             r["base_occurrences"], r["head_occurrences"])
            for r in report["differential"]
        ] == [(p, TARGET, "inherited", 1, 1) for p in PARENTS]
    core = head["functional_core"]
    assert core["edge_counts"]["effect_dependency"] == 2
    assert [(p, e["target"], e["status"], e["specifier"]) for p, e in edges(core)] == [
        ("drop.ts", TARGET, "effect_dependency", "./index.ts"),
        ("lift.ts", TARGET, "effect_dependency", spec),
    ]
    coverage = layered["head"]["layer_coverage"]
    exact = "exact-relative-tree-path"
    resolution = exact if spec == "./index.ts" else "heuristic-relative"
    assert [(p, e["target"], e["resolution"]) for p, e in edges(coverage)] == [
        ("drop.ts", TARGET, exact),
        ("lift.ts", TARGET, resolution),
    ]
    assert coverage["edge_counts"]["outward_heuristic_candidate"] == int(resolution != exact)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("spec", [".", "./"])
def test_missing_index(seed, spec):
    """Reject a missing index reported as a package or a conclusive scan."""
    rng = random.Random(seed)
    head, standalone, layered = reports(spec, False, rng)
    assert reports(spec, False, rng) == (head, standalone, layered)
    for report in (standalone, layered):
        assert sum(report["summary"].values()) == 0
        assert report["differential"] == []
    assert head["scope"]["status"] == "partial"
    assert [(g["path"], g["reason"]) for g in head["scope"]["partial"]] == [
        (p, "unresolved-relative") for p in PARENTS
    ]
    for view in (head["functional_core"], layered["head"]["layer_coverage"]):
        assert view["edge_counts"]["unresolved"] == 2
        assert [(p, e["target"], e["status"]) for p, e in edges(view)] == [
            (p, None, "unresolved") for p in PARENTS
        ]


@pytest.mark.parametrize("spec", ["lodash", "@scope/pkg", ".hidden"])
def test_package_stays_symbolic(spec):
    """Reject resolving a package against the available local index."""
    head, _, layered = reports(spec, True, random.Random(0))
    target = "package:" + spec
    assert head["scope"]["status"] == "conclusive"
    assert dict(edges(head["functional_core"]))["lift.ts"]["target"] == target
    coverage = layered["head"]["layer_coverage"]
    edge = dict(edges(coverage))["lift.ts"]
    assert (edge["target"], edge["resolution"]) == (target, "package-symbolic")

