"""Binding revision orders (R-chiron-342-1). Only unchanged intent can renew a citation.

The sequence oracle tracks versions and cord counts independently of the digests.
Build plans vary step and oracle citations separately to check each kind of coverage.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256
from random import Random

import pytest
from jsonschema import Draft202012Validator

from factory_core.build_plan import (
    CONSTRUCTION_REGENERATE,
    BuildPlan,
    BuildPlanBundle,
    BuildStep,
    OracleLink,
    PatternCatalog,
    PatternDefinition,
    verify_build_plan,
)
from factory_core.manifest import digest_obj
from factory_core.provenance import (
    CLAIM_TASK,
    PHASE_ARCHITECTURE,
    PHASE_OPERATIONAL_MATURITY,
    PHASE_PRODUCT_SPECIFICATION,
    IntentBackreference,
    IntentItem,
    PhaseArtifact,
    ProvenanceBundle,
    ProvenanceClaim,
    ProvenanceReport,
    verify_intent_provenance,
)
from factory_runtime.schema import load_schema, validate_document


def _digest(text: str) -> str:
    return "sha256:" + sha256(text.encode()).hexdigest()


def _artifact(phase: str, *items: IntentItem, version: int = 0) -> PhaseArtifact:
    return PhaseArtifact(
        artifact_id=f"sheet-{phase}",
        phase=phase,
        version=str(version),
        source_digest=_digest(f"{phase}-{version}"),
        human_ratifier="human-1",
        validator_ratifier="validator-1",
        items=items,
    )


def _fold(version: int, cords: int, *predecessors: IntentBackreference) -> PhaseArtifact:
    return _artifact(
        PHASE_PRODUCT_SPECIFICATION,
        IntentItem("fold", f"Bind with {cords} cords.", supersedes=predecessors),
        version=version,
    )


def _phases(product: PhaseArtifact) -> tuple[PhaseArtifact, ...]:
    return (
        product,
        _artifact(PHASE_ARCHITECTURE, IntentItem("jig", "Use one folding jig.")),
        _artifact(PHASE_OPERATIONAL_MATURITY, IntentItem("count", "Check the cord count.")),
    )


def _reference(artifact: PhaseArtifact) -> IntentBackreference:
    return artifact.backreference(artifact.items[0])


def _trust(artifacts: tuple[PhaseArtifact, ...]) -> dict[str, str]:
    return {artifact.artifact_id: artifact.content_digest for artifact in artifacts}


def _assert_report(
    report: ProvenanceReport,
    product: PhaseArtifact,
    citations: dict[str, IntentBackreference],
    rejected: set[str],
    repeated: bool,
) -> None:
    item = product.items[0]
    expected = citations.keys() - rejected
    assert report.satisfied is (not rejected and not repeated), report
    assert len(report.resolved_claims) == len(expected)
    assert {claim.claim_id for claim in report.resolved_claims} == expected
    for claim in report.resolved_claims:
        assert claim.kind == CLAIM_TASK
        assert claim.artifact_id == product.artifact_id
        assert claim.artifact_digest == product.content_digest
        assert claim.item_id == item.item_id
        assert claim.intent_digest == citations[claim.claim_id].intent_digest == item.intent_digest
        assert claim.canonical_statement == item.canonical_statement

    assert len(report.issues) == len(rejected) + int(repeated), report.issues
    if repeated:
        assert report.issues.count(f"phase-duplicate:{PHASE_ARCHITECTURE}:2") == 1
    for task in rejected:
        # Either digest check may refuse the claim. Match the complete ID exactly once.
        allowed = {
            f"intent-digest-mismatch:{task}:{product.artifact_id}:{item.item_id}",
            f"backreference-artifact-digest-mismatch:{task}:{product.artifact_id}",
        }
        assert sum(issue in allowed for issue in report.issues) == 1, report.issues


def _check(
    product: PhaseArtifact,
    citations: dict[str, IntentBackreference],
    rejected: set[str],
    repeated: bool = False,
) -> None:
    artifacts = _phases(product)
    if repeated:
        artifacts += (replace(artifacts[1], artifact_id="second-jig-sheet"),)
    trusted = _trust(artifacts)
    groups = [citations]
    if len(citations) > 1:
        groups.extend({task: ref} for task, ref in citations.items())
    for group in groups:
        claims = tuple(ProvenanceClaim(task, CLAIM_TASK, ref) for task, ref in group.items())
        direct = verify_intent_provenance(artifacts, claims, trusted)
        bundled = ProvenanceBundle(artifacts, claims, trusted).verify()
        for report in (direct, bundled):
            _assert_report(report, product, group, rejected.intersection(group), repeated)


@pytest.mark.parametrize("repeated", [False, True])
def test_changed_statement_cannot_be_accepted_or_masked_by_a_repeated_phase(repeated: bool) -> None:
    original = _fold(0, 2)
    old = _reference(original)
    citations = {"task": old}
    _check(original, citations, set())
    _check(_fold(1, 3, old), citations, {"task"}, repeated)


def test_unchanged_renewal_requires_the_exact_predecessor() -> None:
    old = _reference(_fold(0, 2))
    _check(_fold(1, 2, old), {"task": old}, set())
    _check(_fold(1, 2), {"task": old}, {"task"})


def test_refreshed_task_resolves_the_replacement_statement() -> None:
    old = _reference(_fold(0, 2))
    current = _fold(1, 3, old)
    _check(current, {"task": _reference(current)}, set())


def test_rejections_cannot_be_attributed_to_a_similarly_named_task() -> None:
    old = _reference(_fold(0, 2))
    current = _fold(1, 3, old)
    citations = {"task-1": old, "task-10": _reference(current), "task-100": old}
    _check(current, citations, {"task-1", "task-100"})


def _sheet(phase: str, name: str, *items: IntentItem) -> PhaseArtifact:
    return PhaseArtifact(
        artifact_id=name,
        phase=phase,
        version="0",
        source_digest=digest_obj(name),
        human_ratifier="reviewer-1",
        validator_ratifier="reviewer-2",
        items=items,
    )


def test_colons_in_task_and_item_ids_cannot_merge_two_rejections() -> None:
    # The task and item IDs can each contain a namespace. Joining the fields
    # with colons gives "task:sheet:sheet:fold" for both distinct claims.
    before = _sheet(
        PHASE_PRODUCT_SPECIFICATION,
        "sheet",
        IntentItem("sheet:fold", "Make two folds."),
        IntentItem("fold", "Bind with 2 cords."),
    )
    folds, cords = (before.backreference(item) for item in before.items)
    after = replace(
        before,
        version="1",
        source_digest=digest_obj("updated sheet"),
        items=(
            IntentItem("sheet:fold", "Make three folds.", (folds,)),
            IntentItem("fold", "Bind with 3 cords.", (cords,)),
        ),
    )
    phases = (
        after,
        _sheet(PHASE_ARCHITECTURE, "tools", IntentItem("jig", "Use a jig.")),
        _sheet(PHASE_OPERATIONAL_MATURITY, "checks", IntentItem("count", "Count the cords.")),
    )
    first = ProvenanceClaim("task", CLAIM_TASK, folds)
    second = ProvenanceClaim("task:sheet", CLAIM_TASK, cords)
    for phase in (before, *phases):
        validate_document("phase-artifact", phase.body())
    # The current evidence bundle uses the v2 claims schema, including its local refs.
    schema = load_schema("evidence-bundle-v2")
    validation = Draft202012Validator({"$defs": schema["$defs"], **schema["properties"]["claims"]})
    validation.validate([first.to_dict(), second.to_dict()])
    original = (before, *phases[1:])
    original_trust = {phase.artifact_id: phase.content_digest for phase in original}
    assert ProvenanceBundle(original, (first, second), original_trust).verify().satisfied

    trust = {phase.artifact_id: phase.content_digest for phase in phases}
    prefixes = ("intent-digest-mismatch:", "backreference-artifact-digest-mismatch:")
    # Renaming a task must not change how many stale citations are reported.
    control = replace(second, claim_id="task:other")
    groups = ((first,), (second,), (first, control), (first, second), (second, first))
    counts = []
    for claims in groups:
        bundle = ProvenanceBundle(phases, claims, trust)
        direct = verify_intent_provenance(phases, claims, trust)
        bundled = ProvenanceBundle.from_dict(bundle.to_dict()).verify()
        for report in (direct, bundled):
            assert not report.satisfied
            assert report.resolved_claims == ()
            assert all(issue.startswith(prefixes) for issue in report.issues)
        counts.append((len(direct.issues), len(bundled.issues)))
    # Each rejection contributes one mismatch, regardless of order or verification path.
    assert counts == [(len(group), len(group)) for group in groups]


def test_return_to_two_cords_rejects_only_the_three_cord_citation() -> None:
    first = _reference(_fold(0, 2))
    middle = _reference(_fold(1, 3, first))
    current = _fold(2, 2, first, middle)
    citations = {"first": first, "middle": middle, "current": _reference(current)}
    _check(current, citations, {"middle"})


def _prefixes(
    seed: int,
) -> Iterator[tuple[PhaseArtifact, dict[str, IntentBackreference], set[str], bool]]:
    rng = Random(seed)
    product = _fold(0, 2)
    cords = [2]
    references = [_reference(product)]
    cited = {"task-1": 0, "task-10": 0, "task-2": 0}
    valid = {0}
    for _ in range(50):
        action = rng.choice(("change", "renew", "omit", "refresh", "replay"))
        latest = len(cords) - 1
        if action in ("refresh", "replay"):
            task = rng.choice(tuple(cited))
            cited[task] = latest if action == "refresh" else rng.randrange(latest + 1)
        else:
            count = cords[latest]
            if action == "change":
                count = rng.choice([n for n in (2, 3, 4) if n != count])
            declared = [] if action == "omit" else [latest]
            declared.extend(i for i in range(latest) if rng.choice((False, True)))
            rng.shuffle(declared)
            version = len(cords)
            valid = {version} | {i for i in declared if cords[i] == count}
            product = _fold(version, count, *(references[i] for i in declared))
            cords.append(count)
            references.append(_reference(product))

        order = rng.sample(list(cited), len(cited))
        citations = {task: references[cited[task]] for task in order}
        rejected = {task for task, version in cited.items() if version not in valid}
        yield product, citations, rejected, rng.choice((False, True))


@pytest.mark.parametrize("seed", range(10))
def test_revision_orders(seed: int) -> None:
    """Catch lost, duplicated or retargeted citations after any revision or task edit."""
    for prefix, inputs in enumerate(_prefixes(seed), start=1):
        try:
            _check(*inputs)
        except AssertionError as error:
            error.add_note(f"seed={seed}, prefix={prefix}")
            raise


def _links(product: PhaseArtifact, strategy: PhaseArtifact) -> tuple[OracleLink, ...]:
    return tuple(
        OracleLink(product.backreference(expectation), strategy.backreference(oracle))
        for expectation, oracle in zip(product.items, strategy.items, strict=True)
    )


def _plan(artifacts: tuple[PhaseArtifact, ...]) -> BuildPlanBundle:
    product, architecture, strategy = artifacts
    pattern = PatternDefinition(
        pattern_id="binding",
        version="1",
        artifact_digest=_digest("binding"),
        qualification_evidence_digest=_digest("trial"),
        mechanism={"kind": "source-generator", "required_configuration": ["operation"]},
    )
    catalog = PatternCatalog(catalog_id="folds", version="1", patterns=(pattern,))
    step = BuildStep(
        step_id="bind",
        pattern_id=pattern.pattern_id,
        pattern_digest=pattern.content_digest,
        configuration={"operation": "bind"},
        intent_backreferences=tuple(
            artifact.backreference(item)
            for artifact in (product, architecture)
            for item in artifact.items
        ),
    )
    plan = BuildPlan(
        plan_id="binding-plan",
        version="1",
        run_id="run-1",
        target_digest=_digest("target"),
        construction_mode=CONSTRUCTION_REGENERATE,
        max_build_attempts=2,
        build_input_digest=_digest("input"),
        pattern_catalog_digest=catalog.content_digest,
        phase_artifact_digests={artifact.phase: artifact.content_digest for artifact in artifacts},
        steps=(step,),
        oracle_links=_links(product, strategy),
    )
    return BuildPlanBundle(
        catalog=catalog,
        trusted_catalog_digest=catalog.content_digest,
        plan=plan,
        provenance=ProvenanceBundle(artifacts, (), _trust(artifacts)),
        expected_run_id=plan.run_id,
        expected_target_digest=plan.target_digest,
        expected_build_input_digest=plan.build_input_digest,
    )


def _check_coverage(bundle: BuildPlanBundle, expected: int, *, ready: bool) -> None:
    report = verify_build_plan(bundle)
    # Each link in these plans covers a distinct product expectation.
    assert report.verified_oracle_link_count == expected, report
    assert report.covered_expectation_count == expected, report
    assert report.ready is ready, report.issues
    if ready:
        assert report.issues == ()
    else:
        assert any(
            "intent-digest-mismatch:" in issue
            or "backreference-artifact-digest-mismatch:" in issue
            or issue.startswith("build-plan-oracle-coverage-missing:")
            for issue in report.issues
        ), report.issues


@pytest.mark.parametrize("declared", [False, True])
def test_unchanged_oracle_link_needs_a_declared_renewal(declared: bool) -> None:
    old = _reference(_fold(0, 2))
    renewed = _fold(1, 2, old) if declared else _fold(1, 2)
    bundle = _plan(_phases(renewed))
    link = replace(bundle.plan.oracle_links[0], expectation=old)
    plan = replace(bundle.plan, oracle_links=(link,))
    _check_coverage(replace(bundle, plan=plan), int(declared), ready=declared)


def test_rejected_step_citation_leaves_an_implementation_gap_with_a_current_oracle() -> None:
    # Keep these two kinds of coverage independent. Relaxing this check would let
    # a current oracle hide a step that still implements the old requirement.
    original = _fold(0, 2)
    previous = _plan(_phases(original))
    current = _fold(1, 3, _reference(original))
    bundle = _plan(_phases(current))
    _check_coverage(bundle, 1, ready=True)

    plan = replace(bundle.plan, steps=previous.plan.steps)
    validate_document("build-plan", plan.body())
    report = verify_build_plan(replace(bundle, plan=plan))

    assert not report.ready
    assert report.verified_oracle_link_count == 1
    assert report.covered_expectation_count == 1
    gap = "build-plan-implementation-coverage-missing:"
    assert [issue for issue in report.issues if issue.startswith(gap)] == [
        f"{gap}{current.artifact_id}:fold"
    ]
    mismatches = (
        "build-plan-provenance:intent-digest-mismatch:",
        "build-plan-provenance:backreference-artifact-digest-mismatch:",
    )
    assert sum(issue.startswith(mismatches) for issue in report.issues) == 1


def _change_first_item(artifact: PhaseArtifact, statement: str) -> PhaseArtifact:
    # A single replacement can contain both a changed item and a genuine renewal.
    renewed = tuple(
        replace(item, supersedes=(artifact.backreference(item),)) for item in artifact.items
    )
    changed = replace(renewed[0], canonical_statement=statement)
    return replace(artifact, version="1", items=(changed, *renewed[1:]))


@pytest.mark.parametrize("sibling", [False, True])
@pytest.mark.parametrize("phase", [PHASE_PRODUCT_SPECIFICATION, PHASE_OPERATIONAL_MATURITY])
def test_rejected_oracle_link_loses_only_its_own_credit(phase: str, sibling: bool) -> None:
    product, architecture, strategy = _phases(_fold(0, 2))
    if sibling:
        product = replace(product, items=(*product.items, IntentItem("loop", "Close the loop.")))
        strategy = replace(
            strategy, items=(*strategy.items, IntentItem("check", "Check the loop."))
        )
    previous = _links(product, strategy)
    if phase == PHASE_PRODUCT_SPECIFICATION:
        product = _change_first_item(product, "Bind with 3 cords.")
    else:
        strategy = _change_first_item(strategy, "Check for 3 cords.")

    bundle = _plan((product, architecture, strategy))
    _check_coverage(bundle, 1 + int(sibling), ready=True)

    stale = replace(bundle.plan, oracle_links=(previous[0], *bundle.plan.oracle_links[1:]))
    _check_coverage(replace(bundle, plan=stale), int(sibling), ready=False)
    if sibling:
        both_old = replace(bundle.plan, oracle_links=previous)
        _check_coverage(replace(bundle, plan=both_old), 1, ready=False)
