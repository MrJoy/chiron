"""F-chiron-731-1 requires depth-independent reports at the default recursion limit."""

import sys
from dataclasses import replace

import pytest

from factory_core.build_plan import BuildPlanBundle, verify_build_plan
from tests.test_build_plan import _authority, _bundle, _catalog, _plan

STEP_IDS = tuple(f"s{i:04d}" for i in range(10_000))


def _chain(ids: tuple[str, ...], *, closed: bool = False) -> BuildPlanBundle:
    artifacts = _authority()
    catalog = _catalog()
    plan = _plan(artifacts, catalog)
    terminal = ids[:1] if closed else ()
    steps = tuple(
        replace(plan.steps[0], step_id=step_id, depends_on=ids[i + 1 : i + 2] or terminal)
        for i, step_id in enumerate(ids)
    )
    return _bundle(artifacts, catalog, replace(plan, steps=steps))


@pytest.mark.parametrize("reverse", [False, True], ids=["ascending", "descending"])
def test_deep_chain_verifies_every_step(reverse: bool) -> None:
    """Either numbering fails if depth causes an exception, rejection or lost step."""
    bundle = _chain(STEP_IDS[::-1] if reverse else STEP_IDS)
    limit = sys.getrecursionlimit()

    report = verify_build_plan(bundle)

    assert sys.getrecursionlimit() == limit
    assert report.ready is True
    assert report.issues == ()
    assert len(report.verified_step_ids) == 10_000
    assert set(report.verified_step_ids) == set(STEP_IDS)


def test_closed_deep_chain_reports_dependency_cycle() -> None:
    """Reject the cycle and preserve diagnostics for both ends of the closing edge."""
    bundle = _chain(STEP_IDS, closed=True)
    limit = sys.getrecursionlimit()

    report = verify_build_plan(bundle)

    assert sys.getrecursionlimit() == limit
    assert report.ready is False
    assert set(report.issues) == {
        "build-step-dependency-cycle:s9999",
        "build-step-dependency-cycle:s0000",
    }
