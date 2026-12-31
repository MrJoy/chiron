"""U-chiron-2326-1 regression. Changed-path precedence ranks parse uncertainty first.

REVIEW-SCAN coverage partitions count paths once, even with repeated imports.
"""

import random
from hashlib import sha1

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.arch_scan import comparison
from factory_runtime.refactor_graph import Graph
from factory_runtime.review_lenses import architecture
from factory_runtime.review_objects import Catalog
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import ReviewScope

MISSING = b'import "./mist";'
INVALID = rb'import "a\1b";'
PARSE = "parse-uncertain"
UNRESOLVED = "unresolved-dependency"
PATH = "brook.ts"


def catalog(files):
    tree = sha1(repr(files).encode()).hexdigest()
    result = Catalog(tree, tree, trees={"": tree})
    for path, data in files.items():
        oid = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        result.objects[path] = oid
        result.contents[oid] = data
        result.modes[path] = "100644"
    return result


def review(lines, *, sibling=False):
    head = {PATH: b"\n".join(lines) + b"\n"}
    base = {}
    if sibling:
        base["bank.ts"] = head["bank.ts"] = MISSING
    scope = ReviewScope.read(tuple(head), catalog(base), catalog(head))
    authority = Authority(
        {},
        {
            "schema": "factory-arch-policy/1",
            "revision": "r1",
            "sha256": "a" * 64,
            "rules": [
                {"id": "bank", "kind": "forbidden-dependency", "from": ["src/"], "to": ["lib/"]}
            ],
        },
        {},
    )
    graphs = {
        side: Graph.read(scope.snapshots[side].project(set()), authority.arch)
        for side in ("base", "head")
    }
    native = graphs["head"]
    reasons = {i["reason"] for i in native.scan["scope"]["partial"] if i["path"] == PATH}
    report = architecture(scope.snapshots["base"].commit, scope, authority)
    # Bind the receipt to both full scans before the lens collapses per-path gaps.
    full = comparison(
        graphs["base"].objects.commit,
        native.objects.commit,
        {side: graph.scan for side, graph in graphs.items()},
        {side: graph.objects.objects for side, graph in graphs.items()},
        authority.arch["rules"],
    )
    assert report["native"]["digest"] == digest_obj(full)
    return reasons, report["reasons"], report["coverage"]


@pytest.mark.parametrize(
    ("lines", "expected", "native"),
    [
        ([MISSING], UNRESOLVED, {"unresolved-relative"}),
        ([INVALID], PARSE, {"unparseable"}),
        ([INVALID, MISSING], PARSE, {"unparseable", "unresolved-relative"}),
        ([MISSING, INVALID], PARSE, {"unparseable", "unresolved-relative"}),
    ],
)
def test_one_path_has_one_gap(lines, expected, native):
    """Catch first/last wins, discarded scanner evidence and double counting."""
    evidence, reasons, coverage = review(lines)
    assert evidence == native
    assert reasons == [expected]
    assert coverage["gaps"]["items"] == [{"side": "head", "path": PATH, "status": expected}]
    assert coverage["gaps"]["count"] == 1
    assert coverage["selected_paths"] == coverage["changed_paths"] == 1
    for partition in ("head", "changed"):
        assert coverage[partition][expected] == sum(coverage[partition].values()) == 1


@pytest.mark.parametrize("seed", range(10))
def test_staged_imports_match_batch(seed):
    """Repeated observations must neither outweigh a parse gap nor reclassify a sibling."""
    rng = random.Random(seed)
    lines = [INVALID, MISSING] + rng.choices([INVALID, MISSING], k=rng.randrange(1, 8))
    batch = review(lines, sibling=True)
    rng.shuffle(lines)
    staged = []
    for line in lines:
        staged.append(line)
        result = review(staged, sibling=True)
        _, reasons, coverage = result
        expected = PARSE if INVALID in staged else UNRESOLVED
        assert reasons == sorted({expected, UNRESOLVED})
        assert coverage["selected_paths"] == 2
        assert coverage["changed_paths"] == 1
        assert coverage["changed"][expected] == sum(coverage["changed"].values()) == 1
        assert coverage["head"][UNRESOLVED] == 1 + (expected == UNRESOLVED)
        assert coverage["head"][PARSE] == int(expected == PARSE)
        assert sum(coverage["head"].values()) == 2
    assert result == batch
