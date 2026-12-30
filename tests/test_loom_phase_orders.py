"""U-chiron-965-1. Only selected behavior may enter the agreement inventory."""

import html
import json
import random
from pathlib import Path

import pytest

from harness.agreement_contract import derive_regions
from harness.phase_compiler import update, verify
from harness.run_guidance import APPLICATION_SCHEMA, CONTRACT_SCHEMA, admit, update_artifacts
from tests.test_run_guidance import (
    AGREEMENT_CONTRACT_SCHEMA,
    AGREEMENT_INVENTORY_SCHEMA,
    _write_closed_semantic_union,
    digest,
    reference,
    review_for,
    selected_documents,
    write_canonical,
)

CASES = (
    "x\n- **G-A**",
    "Twill\n- **G-WEFT** blue | gold ",
    "inline - **G-A**",
    "x\n  - **G-A**",
    "plain\nmultiline",
    "blue | gold ",
    "x\u2028- **G-WARP**",
    "x\r\n- **G-A**\r- **G-B**",
    "x\n<!-- FACTORY-SEMANTIC-UNION:END -->",
    "x\n- **G-A**\n- **G-B**",
)
PRODUCT = "product-specification.md"
FILES = (PRODUCT, "architecture.md", "testing-strategy.md")


def prepare(tmp_path: Path, texts: dict[str, str]):
    root = tmp_path / "run"
    root.mkdir()
    selector_path, sources, selector = selected_documents(tmp_path)
    doc = selector["documents"][-1]
    template = doc["obligations"][0]
    doc["obligations"] = [dict(template, obligation_id=k, text=v) for k, v in texts.items()]
    selector["documents"] = [doc]
    sources = {"security-standard": sources["security-standard"]}
    write_canonical(selector_path, selector)
    config = [f"factory-run-guidance={selector_path}"] + [
        f"{name}={path}" for name, path in sources.items()
    ]
    config_digests = [
        f"{entry.split('=', 1)[0]}={digest(Path(entry.split('=', 1)[1]).read_bytes())}"
        for entry in config
    ]
    admission = admit(
        root,
        run_id="guide-r1",
        generation=1,
        config_sources=config,
        config_digests=config_digests,
    )
    assert admission["schema_version"] == CONTRACT_SCHEMA
    assert admission["state"] == "pending-application"
    write_canonical(
        root / "harness.json",
        {
            "schema_version": "factory-harness/2",
            "run_id": "guide-r1",
            "validator_agent": "codex",
            "guidance_contract_version": CONTRACT_SCHEMA,
            "guidance_generation": 1,
            "guidance_state": "pending-application",
            "guidance_selection_digest": admission["selection_digest"],
            "guidance_source_digests": admission["source_digests"],
            "agreement_contract_version": "factory-agreement-contract/1",
            "agreement_requirement_region_families": ["authored-product", "run-guidance"],
        },
    )
    artifacts = root / "artifacts"
    (artifacts / "guidance").mkdir(parents=True)
    (artifacts / "product-specification.md").write_text(
        "# Product Specification\n\n- **R1.1** Existing behavior remains available.\n"
    )
    (artifacts / "architecture.md").write_text("# Architecture\n")
    (artifacts / "testing-strategy.md").write_text("# Testing Strategy\n")
    selection_digest = str(admission["selection_digest"])
    applications: list[dict[str, object]] = [
        {
            "obligation_id": key,
            "disposition": "applied",
            "basis": "The protected input boundary is in the authorized change surface.",
            "acceptance_obligation_ids": ["accept-" + key.lower()],
            "process_checkpoint_ids": [],
            "construction_requirement_ids": [],
        }
        for key in texts
    ]
    for row in applications:
        obligation_id = str(row["obligation_id"])
        row["independent_review"] = review_for(
            root,
            selection_digest,
            obligation_id,
            row,
        )
    application = {
        "schema_version": APPLICATION_SCHEMA,
        "run_id": "guide-r1",
        "generation": 1,
        "selection_digest": selection_digest,
        "obligations": applications,
    }
    write_canonical(artifacts / "guidance" / "application.json", application)
    update_artifacts(root, artifacts)
    spec = artifacts / PRODUCT
    _write_closed_semantic_union(artifacts, spec)
    return root, artifacts


def check_ids(root, artifacts, texts):
    stored = json.loads((root / "guidance/selection.json").read_bytes())
    assert [(o["obligation_id"], o["text"]) for d in stored["documents"]
            for o in d["obligations"]] == list(texts.items())
    region, = derive_regions(artifacts / PRODUCT, ["run-guidance"])
    assert [key for key, body in region.requirements] == list(texts)
    for key, body in region.requirements:
        for line in texts[key].splitlines():
            assert line in html.unescape(body)


def inventory(root, artifacts, ids):
    spec = artifacts / PRODUCT
    expected = {"authored-product": ["R1.1"], "run-guidance": ids}
    regions = derive_regions(spec, ["authored-product", "run-guidance"])
    inventory_source = root / "evidence" / "agreement" / "participant-inventory.txt"
    inventory_source.parent.mkdir(parents=True, exist_ok=True)
    inventory_source.write_text("generated route inventory\n")
    inventory_reference = reference(root, inventory_source)
    inventory = {
        "schema_version": AGREEMENT_INVENTORY_SCHEMA,
        "run_id": "guide-r1",
        "requirement_regions": [
            {
                "family": region.family,
                "region_digest": region.region_digest,
                "requirements": [
                    {
                        "requirement_id": requirement_id,
                        "criticality": "critical",
                        "derivation": "mechanical",
                        "derivation_evidence": inventory_reference,
                        "basis": (
                            "Generated route inventory retained at "
                            f"{inventory_reference['digest']}."
                        ),
                        "limitations": [],
                        "participants": [f"path-{requirement_id.lower().replace('.', '-')}"],
                    }
                    for requirement_id in expected[region.family]
                ],
            }
            for region in regions
        ],
    }
    inventory_digest = write_canonical(
        artifacts / "agreement" / "participant-inventory.json", inventory
    )
    entries = [
        {
            "requirement_id": requirement_id,
            "single_path_basis": (
                f"Mechanical inventory {inventory_reference['digest']} names one participant."
            ),
            "shared_authority": None,
            "semantic_residue": None,
            "agreement_oracle": None,
            "producer_mismatch": None,
            "consumer_mismatch": None,
            "axes": [],
        }
        for region in regions
        for requirement_id in expected[region.family]
    ]
    write_canonical(
        artifacts / "agreement" / "contract.json",
        {
            "schema_version": AGREEMENT_CONTRACT_SCHEMA,
            "run_id": "guide-r1",
            "participant_inventory_digest": inventory_digest,
            "entries": entries,
        },
    )


def snapshot(artifacts):
    return {name: (artifacts / name).read_bytes() for name in FILES}


def regenerate(root, artifacts, texts):
    update(root, artifacts)
    verify(root, artifacts)
    check_ids(root, artifacts, texts)
    first = snapshot(artifacts)
    update(root, artifacts)
    verify(root, artifacts)
    assert snapshot(artifacts) == first
    return first


@pytest.mark.parametrize("text", CASES)
def test_continuation_never_adds_a_requirement(tmp_path, text):
    texts = {"G-WARP": text}
    root, artifacts = prepare(tmp_path, texts)
    check_ids(root, artifacts, texts)
    inventory(root, artifacts, list(texts))
    regenerate(root, artifacts, texts)


def test_faithful_inventory_survives_a_bullet_in_prose(tmp_path):
    texts = {"G-WARP": CASES[0]}
    root, artifacts = prepare(tmp_path, texts)
    inventory(root, artifacts, ["G-WARP"])
    regenerate(root, artifacts, texts)


def test_inventory_cannot_add_an_unselected_bullet(tmp_path):
    from agreement_contract import AgreementContractError

    root, artifacts = prepare(tmp_path, {"G-WARP": CASES[0]})
    inventory(root, artifacts, ["G-WARP", "G-A"])
    with pytest.raises(AgreementContractError, match="membership differs"):
        update(root, artifacts)


def reorder(artifacts, rng):
    for name, raw in snapshot(artifacts).items():
        starts = [i for i, line in enumerate(raw.split(b"\n"))
                  if line.startswith(b"<!-- FACTORY-") and line.endswith(b":BEGIN -->")]
        lines = raw.rstrip(b"\n").split(b"\n")
        blocks = [
            b"\n".join(lines[i:j]).rstrip(b"\n")
            for i, j in zip(starts, starts[1:] + [len(lines)], strict=True)
        ]
        rng.shuffle(blocks)
        prefix = b"\n".join(lines[:starts[0]]).rstrip(b"\n")
        (artifacts / name).write_bytes(b"\n\n".join([prefix, *blocks]) + b"\n")


@pytest.mark.parametrize("seed", range(1, 11))
def test_phase_orders_preserve_notes_and_real_requirements(tmp_path, seed):
    """A dropped note, missing selected ID or order-dependent byte fails the trace."""
    rng = random.Random(seed)
    texts = {"G-WARP": CASES[seed - 1], "G-WEFT": "Real selected behavior"}
    copies = []
    for i in range(2):
        directory = tmp_path / str(i)
        directory.mkdir()
        root, artifacts = prepare(directory, texts)
        check_ids(root, artifacts, texts)
        inventory(root, artifacts, list(texts))
        update(root, artifacts)
        copies.append((root, artifacts, random.Random(seed * 100 + i)))
    notes = {name: [] for name in FILES}
    baseline = snapshot(copies[0][1])
    for step, action in enumerate(rng.choices(["note", "shuffle", "inspect"], [4, 4, 2], k=50)):
        name = rng.choice(FILES)
        note = f"Human {seed}/{step} | gold  \n".encode()
        if action == "note":
            notes[name].insert(0, note)
        for root, artifacts, order in copies:
            if action == "note":
                path = artifacts / name
                path.write_bytes(note + path.read_bytes())
            if action == "shuffle":
                reorder(artifacts, order)
            check_ids(root, artifacts, texts)
            result = snapshot(artifacts)
            for file, lines in notes.items():
                assert result[file].startswith(b"".join(lines))
            if step in (24, 49):
                generated = regenerate(root, artifacts, texts)
                for file, lines in notes.items():
                    assert generated[file] == b"".join(lines) + baseline[file]
