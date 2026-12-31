"""U-chiron-2775-1 regression, ARCH-LAYER-SCAN and REVIEW-SCAN coverage and limits.

Each quoted Ink import contributes one edge and one occurrence per matching
rule. A missing or dynamic import costs an edge only. An open comment costs
neither, but its original diagnostic must survive every edit and reread.
"""

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter

import pytest

from factory_runtime.refactor_graph import Graph
from tests.arch_scan_support import (
    REPO_ROOT,
    blob_id,
    commit_all,
    init_repo,
    parse_report,
    specifier_span,
    write_files,
    write_policy,
)
from tests.test_architecture_gap_orders import catalog
from tests.test_independent_arch_layers import comparison, compiled

INK = "print/ink.ts"
ASIDE = "print/aside.ts"
FRONT = "labels/front.ts"
BACK = "labels/back.ts"
SPEC = "../print/ink.ts"
LAST = b'import type { Ink as Last } from "../print/ink.ts";\n'
MISSING = b'import type { Foil } from "../print/foil.ts";\n'
DYNAMIC = b"import(labelPath);\n"
EXACT = "outward_exact_rule_match"
LAYER_RULE = "layer-direction:labels:print"
DECLARATION = {
    "schema": "factory-layer-direction/1",
    "revision": "r1",
    "layers": [{"id": name, "paths": [name + "/"]} for name in ("print", "labels")],
}
ANCHOR = ".rule-review/rules/labels.json"
RULE = {"id": "no-ink", "kind": "forbidden-dependency", "from": ["labels/"], "to": ["print/"]}
PARSE = "parse-uncertain"
UNRESOLVED = "unresolved-dependency"


def imports(prefix, count):
    if count == 1:
        return b'import type { Ink } from "../print/ink.ts";\n'
    return b"".join(
        f'import type {{ Ink as {prefix}{i} }} from "{SPEC}";\n'.encode() for i in range(count)
    )


def sources(front=1, back=1):
    return {
        INK: b"export type Ink = string;\n",
        ASIDE: b"/**/",
        FRONT: imports("Front", front),
        BACK: imports("Back", back),
    }


def commit(repo, files):
    write_files(repo, files)
    return commit_all(repo, "label edit", home=repo.parent)


def working_files(root):
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*") if ".git" not in path.parts and path.is_file()
    }


def cli(repo, base, head, options):
    before = working_files(repo.parent)
    result = subprocess.run(
        [
            sys.executable, "-B", "-s", "-P", "-m", "factory_runtime.cli", *options,
            "--repo", str(repo), "--base", base, "--head", head,
        ],
        cwd=repo.parent,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert working_files(repo.parent) == before
    return result


def replay(repo, base, head, options):
    fresh = shutil.copytree(repo, repo.parent / "fresh")
    first = cli(repo, base, head, options)
    report = parse_report(first)
    for store in (repo, fresh):
        again = cli(store, base, head, options)
        assert again.returncode == 0, again.stderr
        assert again.stdout == first.stdout
    return report


def ink_spans(data):
    return [specifier_span(data, SPEC, occurrence=i) for i in range(data.count(SPEC.encode()))]


def dependencies(data):
    """Fixtures contain Ink lines followed by at most one unresolved import."""
    for span in ink_spans(data):
        yield "import", SPEC, span
    if MISSING in data:
        yield "import", "../print/foil.ts", specifier_span(data, "../print/foil.ts")
    if DYNAMIC in data:
        start = data.index(b"labelPath")
        yield "dynamic-specifier", None, {
            "start_byte": start, "end_byte": start + len(b"labelPath"),
            "line": data[:start].count(b"\n") + 1, "column": DYNAMIC.index(b"labelPath") + 1,
        }


def native_gaps(files):
    for path, data in files.items():
        if data.endswith(b"/*"):
            yield path, "unparseable"
        if MISSING in data:
            yield path, "unresolved-relative"
        if DYNAMIC in data:
            yield path, "dynamic-specifier"


def assert_layer_edges(coverage, rows, files):
    counts = Counter()
    for path, data in files.items():
        row = rows[path]
        assert row["layer"] == path.split("/")[0]
        expected = []
        for kind, spec, span in dependencies(data):
            exact = spec == SPEC
            status = EXACT if exact else "unresolved"
            counts[status] += 1
            expected.append({
                "kind": kind, "span": span, "source_layer": "labels", "status": status,
                "target": "path:" + INK if exact else None,
                "target_blob": rows[INK]["blob"] if exact else None,
                "target_layer": "print" if exact else None,
                "resolution": "exact-relative-tree-path" if exact else "unresolved",
                "rule_id": LAYER_RULE if exact else None,
            })
        assert row["edges"] == expected, path
    assert Counter(coverage["edge_counts"]) == counts
    assert coverage["edge_counts"]["unresolved"] == counts["unresolved"]


def assert_layer_gaps(coverage, scope, rows, files):
    gaps = Counter(native_gaps(files))
    partial = {path for path, _ in gaps}
    assert coverage["status"] == ("partial" if partial else "static-only")
    assert scope["status"] == ("partial" if partial else "conclusive")
    assert scope["files_scanned"] == 4
    assert coverage["file_counts"] == {
        "declared": 4, "undeclared": 0, "partial": len(partial), "static_only": 4 - len(partial),
    }
    for path, row in rows.items():
        assert row["status"] == ("partial" if path in partial else "static-only")
    native = scope["partial"]
    assert Counter((g["path"], g["reason"]) for g in native) == gaps
    expected = list(native)
    for gap in native:
        assert gap["blob"] == rows[gap["path"]]["blob"]
        if gap["reason"] == "unparseable":
            assert gap["span"]["start_byte"] == files[gap["path"]].index(b"/*")
        else:
            expected.append({**gap, "reason": "layer-unresolved"})
    assert len(coverage["partial"]) == len(expected)
    for gap in expected:
        assert gap in coverage["partial"]


def ink_identity(path):
    return {
        "source_path": path, "target": "path:" + INK, "rule_id": LAYER_RULE, "edge_kind": "import",
    }


def assert_layer_snapshot(snapshot, files):
    coverage = snapshot["layer_coverage"]
    scanner = snapshot["scanner_snapshot"]
    rows = {row["path"]: row for row in coverage["files"]}
    assert len(coverage["files"]) == len(rows) == 4
    assert rows.keys() == files.keys()
    assert scanner["commit"] == coverage["commit"]
    assert scanner["tree"] == coverage["tree"]
    assert_layer_edges(coverage, rows, files)
    assert_layer_gaps(coverage, scanner["scope"], rows, files)
    findings = scanner["findings"]
    assert sorted(f["identity"]["source_path"] for f in findings) == [BACK, FRONT]
    for finding in findings:
        path = finding["identity"]["source_path"]
        assert finding["identity"] == ink_identity(path)
        assert [(o["blob"], o["specifier"], o["span"]) for o in finding["occurrences"]] == [
            (rows[path]["blob"], SPEC, span) for span in ink_spans(files[path])
        ]


def assert_inherited(report, files):
    for key in ("differential", "layer_review"):
        assert sorted(r["identity"]["source_path"] for r in report[key]) == [BACK, FRONT]
        for row in report[key]:
            path = row["identity"]["source_path"]
            assert row["identity"] == ink_identity(path)
            assert row["status"] == "inherited"
            if key == "differential":
                count = len(ink_spans(files[path]))
                assert row["base_occurrences"] == row["head_occurrences"] == count
            else:
                assert row["classification"] == "not_new"
    assert Counter(report["summary"]) == Counter(inherited=2)


def test_isolated_comment_changes_only_coverage(tmp_path):
    """A third edge, a second gap or lost evidence on either side breaks the four-file case."""
    repo = tmp_path / "store"
    init_repo(repo, home=tmp_path)
    declaration, pin = write_policy(tmp_path / "layers.json", DECLARATION)
    options = ["arch-layer-scan", "--declaration", str(declaration), "--declaration-sha256", pin]
    clean = sources()
    broken = {**clean, ASIDE: b"/*"}
    base = commit(repo, clean)
    head = commit(repo, {ASIDE: broken[ASIDE]})
    fixed = commit(repo, {ASIDE: clean[ASIDE]})
    opening = replay(repo, base, head, options)
    closing = parse_report(cli(repo, head, fixed, options))
    assert opening["head"] == closing["base"]
    (gap,) = opening["head"]["scanner_snapshot"]["scope"]["partial"]
    assert gap["blob"] == blob_id(repo, head, ASIDE, home=tmp_path)
    for report, left, right in ((opening, base, head), (closing, head, fixed)):
        assert report["schema"] == "factory-arch-layer-scan/1"
        assert report["requested"] == {"base": left, "head": right}
        assert_inherited(report, clean)
        for side, revision in (("base", left), ("head", right)):
            coverage = report[side]["layer_coverage"]
            assert coverage["commit"] == revision
            assert coverage["declaration_sha256"] == pin
            assert_layer_snapshot(report[side], broken if revision == head else clean)


def assert_graph(files, policy):
    # The packet only lists rule matches. Check the public graph for non-matches too.
    graph = Graph.read(catalog(files).project(set()), policy)
    gaps = graph.scan["scope"]["partial"]
    assert Counter((g["path"], g["reason"]) for g in gaps) == Counter(native_gaps(files))
    assert graph.scan["scope"]["status"] == ("partial" if gaps else "conclusive")
    assert Counter(
        (edge.source, edge.span["start_byte"], edge.kind, edge.specifier) for edge in graph.edges
    ) == Counter(
        (path, span["start_byte"], kind, spec)
        for path, data in files.items() for kind, spec, span in dependencies(data)
    )


@pytest.mark.parametrize("seed", range(10))
def test_label_edit_orders(seed):
    """Dropping unresolved imports or counting parse gaps must fail in either edit order."""
    rng = random.Random(seed)
    policy = compiled(DECLARATION)
    clean = sources(rng.randint(1, 5), rng.randint(1, 5))
    first, second = rng.sample([FRONT, BACK], 2)
    edits = {ASIDE: b"/*", first: clean[first] + MISSING, second: clean[second] + DYNAMIC}
    # Some partial parents also have a real import before a malformed tail.
    if seed % 2:
        edits[first] += b"/*"
    for order in (tuple(reversed(edits)), tuple(edits)):
        before = clean.copy()
        for changes in (edits, clean):
            for path in order:
                after = {**before, path: changes[path]}
                assert_graph(after, policy["policy"])
                report = comparison(before, after, policy)
                assert_layer_snapshot(report["base"], before)
                assert_layer_snapshot(report["head"], after)
                assert_inherited(report, clean)
                before = after


def review_store(root, files, *, overlap=False):
    repo = root / "store"
    init_repo(repo, home=root)
    rules = [RULE]
    if overlap:
        rules.append({**RULE, "id": "front-ink", "from": [FRONT]})
    policy, pin = write_policy(root / "policy.json", {
        "schema": "factory-arch-policy/1", "revision": "r1", "rules": rules,
    })
    base = commit(repo, {ANCHOR: policy.read_bytes(), **files})
    options = [
        "review-scan", "--mode", "pr", "--repo-id", "swatches", "--path", "print",
        "--path", "labels", "--policy", str(policy), "--policy-sha256", pin,
        "--anchor-path", ANCHOR, "--anchor-blob", blob_id(repo, base, ANCHOR, home=root),
        "--anchor-sha256", pin,
    ]
    return repo, base, options


def assert_review(packet, base, head, files, *, gap_side="head", overlap=False):
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == "pr"
    subject = packet["subject"]
    assert subject["base"] == subject["merge_base"] == base
    assert subject["head"] == head
    assert sorted(subject["paths"]) == ["labels", "print"]
    anchor = packet["policy"]["anchor"]
    assert anchor["commit"] == base and anchor["path"] == ANCHOR
    assert anchor["sha256"] == packet["policy"]["sha256"]
    payload = {key: value for key, value in packet.items() if key != "packet_digest"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    assert packet["packet_digest"] == "sha256:" + hashlib.sha256(encoded).hexdigest()
    lens = packet["lenses"]["architecture"]
    assert lens["status"] == "partial"
    assert lens["findings"] == lens["uncertain"] == []
    assert lens["omitted_findings"] == 0
    assert_review_gaps(lens, gap_side, MISSING in files[FRONT] or DYNAMIC in files[FRONT])
    assert_history(lens["history"], base, head, files, overlap)


def assert_review_gaps(lens, gap_side, unresolved):
    coverage = lens["coverage"]
    assert coverage["selected_paths"] == 4
    assert coverage["changed_paths"] == 1
    assert Counter(coverage["changed"]) == Counter({PARSE: 1})
    gaps = [(gap_side, ASIDE, PARSE)]
    for side in ("base", "head"):
        if unresolved:
            gaps.append((side, FRONT, UNRESOLVED))
        uncertain = int(side == gap_side)
        assert Counter(coverage[side]) == Counter({
            "observed": 4 - uncertain - unresolved, PARSE: uncertain, UNRESOLVED: int(unresolved),
        })
    assert lens["reasons"] == sorted({status for _, _, status in gaps})
    assert coverage["gaps"]["count"] == len(gaps)
    assert sorted(
        (g["side"], g["path"], g["status"]) for g in coverage["gaps"]["items"]
    ) == sorted(gaps)


def assert_history(history, base, head, files, overlap):
    expected = [("no-ink", BACK), ("no-ink", FRONT)]
    if overlap:
        expected.append(("front-ink", FRONT))
    observed = [(r["rule_id"], r["head"]["source"]["path"]) for r in history]
    assert sorted(observed) == sorted(expected)
    for row in history:
        assert row["status"] == "inherited"
        assert row["edge_kind"] == "import"
        path = row["head"]["source"]["path"]
        spans = ink_spans(files[path])
        quoted = f'"{SPEC}"'.encode()
        digest = "sha256:" + hashlib.sha256(quoted).hexdigest()
        for side, revision in (("base", base), ("head", head)):
            evidence = row[side]
            assert evidence["commit"] == revision
            assert evidence["source"]["path"] == path
            assert evidence["target"]["path"] == INK
            assert evidence["count"] == len(spans)
            assert [(o["path"], o["span"], o["span_sha256"]) for o in evidence["occurrences"]] == [
                (path, span, digest) for span in spans
            ]


@pytest.mark.parametrize("total", [255, 256])
def test_review_keeps_each_import_across_comment_edits(tmp_path, total):
    """A parse-only observation must not spend the last slot or displace an occurrence."""
    files = sources(128, total - 128)
    repo, base, options = review_store(tmp_path, files)
    head = commit(repo, {ASIDE: b"/*"})
    fixed = commit(repo, {ASIDE: b"/**/"})
    packet = replay(repo, base, head, [*options, "--expect-merge-base", base])
    assert_review(packet, base, head, files)
    repaired = cli(repo, head, fixed, [*options, "--expect-merge-base", head])
    assert_review(parse_report(repaired), head, fixed, files, gap_side="base")


@pytest.mark.parametrize("extra", [MISSING, DYNAMIC], ids=["missing", "dynamic"])
def test_review_distinguishes_unresolved_from_parse_uncertainty(tmp_path, extra):
    """255 matches and one unresolved import fit, with two distinct kinds of gap."""
    files = sources(128, 127)
    files[FRONT] += extra
    repo, base, options = review_store(tmp_path, files)
    head = commit(repo, {ASIDE: b"/*"})
    result = cli(repo, base, head, [*options, "--expect-merge-base", base])
    assert_review(parse_report(result), base, head, files)


def assert_refused(result):
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "(incomplete-scope)" in result.stderr


@pytest.mark.parametrize("extra", [LAST, MISSING, DYNAMIC], ids=["exact", "missing", "dynamic"])
def test_review_refuses_real_edge_257(tmp_path, extra):
    """Missing and dynamic imports spend a slot even without another rule match."""
    files = sources(128, 128)
    repo, base, options = review_store(tmp_path, files)
    options += ["--expect-merge-base", base]
    head = commit(repo, {FRONT: files[FRONT] + extra})
    assert_refused(cli(repo, base, head, options))
    broken = commit(repo, {ASIDE: b"/*"})
    assert_refused(cli(repo, base, broken, options))


def test_review_retains_independent_occurrence_limit(tmp_path):
    """An edge-only cap would accept 257 occurrences on 193 edges."""
    # The front imports match twice, giving 64 * 2 + 128 = 256 occurrences per side.
    files = sources(64, 128)
    repo, base, options = review_store(tmp_path, files, overlap=True)
    options += ["--expect-merge-base", base]
    head = commit(repo, {ASIDE: b"/*"})
    assert_review(parse_report(cli(repo, base, head, options)), base, head, files, overlap=True)
    over = commit(repo, {BACK: imports("Back", 129)})
    assert_refused(cli(repo, base, over, options))
