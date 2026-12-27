"""Single-anchor closures keep the selected port direction and the original source."""

from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from rdkit import Chem

from markush.chemistry import molecule
from markush.revisions.mutations import combo_key, term_key
from markush.revisions.structure_locks import validate
from markush.substituents.review.joint_values import display_review, source_ring
from tests.support import stage_01
from tests.support.feedback_followup import read_joint_object
from tests.support.stage1_drawing import good, setup, wait_job

project_client = stage_01.project_client
PATH = "[*:4]CCO[*:5]"
REVERSE = "[*:4]OCC[*:5]"
SAMPLE = b"ID,SMILES\n203a,NC1(CCO1)C#N\n203b,NC1(CCO1)C#N\n"
X_CORE = "N[C:1]([*:4])([*:5])C#N"


def _manual_pair(project_client, variable):
    client, root, _, path = setup(project_client, SAMPLE)
    core = X_CORE if variable else "NC([*:4])([*:5])C#N"
    choices = {"X1": ["C"]} if variable else None
    group = dict(core=core, x_sites=int(variable), atom_choices=choices)
    pin = validate(dict(**group, atoms=[1, 2]), group)
    body = dict(core=core, atom_choices=choices, expected_head=None, pins=[pin])
    job = good(client.post(path, json=body))["job_id"]
    trial = wait_job(client, root, job)
    selected = []
    for key, term in (("203a", PATH), ("203b", REVERSE)):
        expected = combo_key([term] + (["X1=C"] if variable else []))
        family, option = next(
            (family, option)
            for family in trial["families"]
            for option in family["options"]
            if key in family["ids"] and combo_key(option["assignments"][key]) == expected
        )
        selected.append(dict(family=family["key"], option=option["key"], ids=[key]))
    recipe = dict(job_id=job, expected_head=None, selections=selected)
    plan = good(client.post(path + "/preview", json=recipe))
    confirm = dict(expected_head=None, preview_id=plan["preview_id"], confirmed=True)
    applied = good(client.post(path + "/apply", json=confirm))
    if applied.get("job_id"):
        wait_job(client, root, applied["job_id"])
    revision = root + "/revisions/" + applied["revision_id"]
    lock = good(client.post(revision + "/assignment-decisions", json=dict(action="lock", lines=[3])))
    return client, root + "/revisions/" + lock["revision_id"], trial


@pytest.mark.parametrize("variable", [False, True])
def test_opposite_selected_ports_reopen_as_one_ring_without_losing_source(project_client, variable):
    client, revision, trial = _manual_pair(project_client, variable)
    (group,) = good(client.get(revision))["revision"]["data"]["groups"]
    review = revision + "/workspace/variables"
    packet = good(client.get(review))
    assert [c["key"] for c in packet["variables"]] == (["0/X1"] if variable else []) + ["0/R4+R5"]
    column = packet["variables"][-1]
    (value,) = column["values"]
    assert value["ids"] == ["203a", "203b"] and value["lines"] == [2, 3]
    assert column["joint"] and value["ring"]["slots"] == ["R4", "R5"]
    assert {term_key(t) for t in trial["rings"]} == {term_key(PATH), term_key(REVERSE)}
    assert {ring["figure"] for ring in trial["rings"].values()} == {value["ring"]["figure"]}
    if variable:
        assert group["atom_choices"] == {"X1": ["C"]}
        (atom,) = packet["variables"][0]["values"]
        assert atom["term"] == "X1=C" and atom["ids"] == value["ids"]
    for n, (row, term, ends) in enumerate(
        zip(packet["rows"], [PATH, REVERSE], [(2, 4), (4, 2)], strict=True)
    ):
        assert row["rebuilt"] and row["locked"] == bool(n)
        assert combo_key(group["assignments"][row["id"]]) == combo_key(
            [term] + (["X1=C"] if variable else [])
        )
        if variable:
            assert row["cells"]["0/X1"][0]["atoms"] == [1]
        (cell,) = row["cells"]["0/R4+R5"]
        assert cell["atoms"] == [2, 3, 4] and cell["attachments"] == [1]
        assert cell["attachment_by_slot"] == {"R4": 1, "R5": 1}
        assert cell["fragment_by_slot"] == {"R4": ends[0], "R5": ends[1]}
        assert term_key(cell.get("orientation", value)["term"]) == term_key(term)
    assert good(client.get(review)) == packet
    manuscript = good(client.get(revision + "/workspace/manuscript"))
    assert [c["key"] for c in manuscript["actual_columns"]] == [c["key"] for c in packet["variables"]]
    for actual in (False, True):
        request = dict(
            digest=packet["digest"],
            variables=[c["key"] for c in packet["variables"]],
            actual=actual,
            editable=True,
        )
        response = client.post(review + "/word", json=request)
        assert response.status_code == 200
        doc = Document(BytesIO(response.content))
        paragraphs = [p.text for p in doc.paragraphs]
        assert any("R4、R5共同成环" in p for p in paragraphs)
        assert any("X1" in p for p in paragraphs) == variable
        for key, left, right in (("203a", 3, 5), ("203b", 5, 3)):
            assert any(
                key in p and f"共享原子 2，R4 → 片段原子 {left}、R5 → 片段原子 {right}" in p
                for p in paragraphs
            )
        if actual:
            assert paragraphs.count("第 1 项 · 2 次 · 编号 203a、203b") == 1 + int(variable)
        else:
            assert len(doc.tables) == 1 + int(variable)
            assert all(t.rows[1].cells[2].paragraphs[0].text == "203a、203b" for t in doc.tables)
        with ZipFile(BytesIO(response.content)) as archive:
            (binary,) = [archive.read(n) for n in archive.namelist() if n.endswith(".bin")]
        figure = read_joint_object(binary, value["ring"])
        assert Chem.MolToSmiles(figure) == value["ring"]["figure"]
    assert good(client.get(review)) == packet


@pytest.mark.parametrize("choices", [["C"], ["C", "N"], ["C", "CH"]])
def test_only_the_explicit_single_carbon_domain_closes_for_another_site_number(project_client, choices):
    client, root, batch, _ = setup(project_client, b"ID,SMILES\nring,NC1(CCO1)C#N\nfree,NC(F)(Cl)C#N\n")
    group = dict(
        name="G",
        core="[NH2:1][C:2]([*:9])([*:12])C#N",
        x_sites=2,
        atom_choices={"X1": ["N"], "X2": choices},
        assignments={
            "ring": ["[*:9]CCO[*:12]", "X1=N", "X2=C"],
            "free": ["F[*:9]", "Cl[*:12]", "X1=N", "X2=C"],
        },
    )
    head, result = stage_01.save_rules(client, root, batch, [group])
    assert result["verified_ids"] == ["ring", "free"]
    packet = good(client.get(root + "/revisions/" + head + "/workspace/variables"))
    ring, free = packet["rows"]
    assert set(free["cells"]) == {"0/X1", "0/X2", "0/R9", "0/R12"}
    if choices == ["C"]:
        assert set(ring["cells"]) == {"0/X1", "0/X2", "0/R9+R12"}
        assert packet["variables"][-1]["values"][0]["ids"] == ["ring"]
        assert all(
            c["values"][0]["ids"] == ["free"] for c in packet["variables"] if c["slot"] in ("R9", "R12")
        )
    else:
        assert set(ring["cells"]) == set(free["cells"])
        assert not any(c.get("joint") for c in packet["variables"])


@pytest.mark.parametrize("alignment", ["ambiguous", "unavailable", "limit", None])
def test_unlocated_ring_is_not_projected(alignment):
    for core in (X_CORE, "NC([*:4])([*:5])C#N"):
        group = dict(core=core, x_sites=1, atom_choices={"X1": ["C"]}, assignments={"a": [PATH, "X1=C"]})
        assert source_ring(molecule(core), PATH, group, {}, "a", alignment=alignment) is None


def test_missing_or_conflicting_cell_cannot_borrow_the_other_end():
    core = "NC([*:4])([*:5])C#N"
    ring = source_ring(molecule(core), PATH, dict(core=core), {}, "a")
    item = dict(id=1, ring=ring, term=PATH, lines=[2], ids=["a"], sites=ring["slots"])
    columns = [dict(key="0/" + s, slot=s, group="G", values=[deepcopy(item)]) for s in ring["slots"]]
    cell = dict(id=1, atoms=[2, 3, 4], attachments=[1], alignment="unique")
    row = dict(line=2, cells={c["key"]: [deepcopy(cell)] for c in columns})
    snapshot = dict(variables=columns, rows=[row])
    assert len(display_review(snapshot)["variables"]) == 1
    row["cells"]["0/R5"][0]["attachments"] = [5]
    with pytest.raises(ValueError, match="定位"):
        display_review(snapshot)
    row["cells"].pop("0/R5")
    with pytest.raises(ValueError, match="定位"):
        display_review(snapshot)


@pytest.mark.parametrize("names, interchangeable", [(("L1", "L2"), True), (("L1", "Q2"), False)])
def test_named_roles_keep_their_labels_and_only_interchangeable_directions_merge(
    project_client, names, interchangeable
):
    client, root, batch, _ = setup(project_client, SAMPLE)
    core = X_CORE + f" |$;;{names[0]};{names[1]};;$|"
    group = dict(
        name="G",
        core=core,
        x_sites=1,
        atom_choices={"X1": ["C"]},
        assignments={"203a": [PATH, "X1=C"], "203b": [REVERSE, "X1=C"]},
    )
    head, result = stage_01.save_rules(client, root, batch, [group])
    assert result["verified_ids"] == ["203a", "203b"]
    url = root + "/revisions/" + head + "/workspace/variables"
    packet = good(client.get(url))
    column = packet["variables"][-1]
    assert column["label"] == "、".join(names) + "共同成环"
    assert [v["ids"] for v in column["values"]] == (
        [["203a", "203b"]] if interchangeable else [["203a"], ["203b"]]
    )
    assert bool(packet["rows"][0].get("swaps")) == interchangeable
    for actual in (False, True):
        response = client.post(
            url + "/word", json=dict(digest=packet["digest"], variables=[column["key"]], actual=actual)
        )
        assert response.status_code == 200
        doc = Document(BytesIO(response.content))
        assert any(column["label"] in p.text for p in doc.paragraphs)
        assert any(
            "203b" in p.text and f"{names[0]} → 片段原子 5、{names[1]} → 片段原子 3" in p.text
            for p in doc.paragraphs
        )


def test_shared_carbon_stereoisomers_stay_distinct_and_symmetric_arms_have_no_guessed_direction(
    project_client,
):
    client, root, batch, _ = setup(
        project_client, b"ID,SMILES\na,N[C@]1(CCO1)C#N\nb,N[C@@]1(CCO1)C#N\nc,NC1(CC1)C#N\n"
    )
    group = dict(
        name="G",
        core=X_CORE,
        x_sites=1,
        atom_choices={"X1": ["C"]},
        assignments={"a": [PATH, "X1=C"], "b": [PATH, "X1=C"], "c": ["[*:4]CC[*:5]", "X1=C"]},
    )
    head, result = stage_01.save_rules(client, root, batch, [group])
    assert result["verified_ids"] == ["a", "b", "c"]
    packet = good(client.get(root + "/revisions/" + head + "/workspace/variables"))
    column = packet["variables"][-1]
    assert column["slot"] == "R4+R5"
    assert [v["ids"] for v in column["values"]] == [["a"], ["b"], ["c"]]
    assert {v["ring"]["stereo"] for v in column["values"][:2]} == {"R", "S"}
    symmetric = packet["rows"][-1]["cells"]["0/R4+R5"][0]
    assert "fragment_by_slot" not in symmetric and "port_note" not in symmetric


def test_legacy_snapshot_recovers_actual_ends_only_from_the_saved_row(project_client):
    from markush.chemistry import import_csv
    from markush.substituents.review.matrix import StaleReview, review_data

    client, root, batch, _ = setup(project_client, SAMPLE)
    group = dict(
        name="G",
        core=X_CORE,
        x_sites=1,
        atom_choices={"X1": ["C"]},
        assignments={"203a": [PATH, "X1=C"], "203b": [REVERSE, "X1=C"]},
    )
    head, checked = stage_01.save_rules(client, root, batch, [group])
    rules = good(client.get(root + "/revisions/" + head))["revision"]["data"]
    for row in checked["validation"]["rows"]:
        for term in row["assignments"][0]["terms"]:
            term.pop("attachment_by_slot", None)
            term.pop("fragment_by_slot", None)
    archived = deepcopy(checked)
    records = import_csv(SAMPLE, retain_unspecified=True)
    matrix = review_data(records, rules, checked, [])
    packet = display_review(matrix)
    assert packet["rows"][1]["cells"]["0/R4+R5"][0]["fragment_by_slot"] == {"R4": 4, "R5": 2}
    assert checked == archived
    assert matrix["rows"][0]["cells"]["0/R4"][0]["attachments"] == [1]
    damaged = deepcopy(matrix)
    damaged["rows"][0]["cells"]["0/X1"][0]["atoms"] = [5]
    with pytest.raises(ValueError, match="原子变量定位"):
        display_review(damaged)
    old_terms = checked["validation"]["rows"][0]["assignments"][0]["terms"]
    next(t for t in old_terms if t["kind"] == "fragment")["atom_indices"] = [2, 3, 5]
    with pytest.raises(StaleReview, match="来源定位"):
        review_data(records, rules, checked, [])


@pytest.mark.parametrize("variable", [True, False])
def test_cached_shared_anchor_trials_and_stale_drafts_cannot_bypass_source_checks(
    project_client, monkeypatch, variable
):
    from markush.substituents.drawing import catalog

    core = X_CORE if variable else "NC([*:4])([*:5])C#N"
    choices = {"X1": ["C"]} if variable else None
    sample = SAMPLE if variable else SAMPLE.replace(b"NC1(CCO1)C#N", b"NC1(CC(N)(C#N)C1)C#N")
    client, root, _, path = setup(project_client, sample)
    body = dict(core=core, atom_choices=choices, expected_head=None)
    other = [dict(core=s) for s in ("CC[*:1]", "NC([*:4])C([*:5])C#N", "C[*:4][*:5]")]
    with monkeypatch.context() as legacy:
        legacy.setattr(catalog, "_shared_anchor_ports", lambda *_: False, raising=False)
        labeled = dict(core=core + " |$;;L1;Q2;;$|", atom_choices=choices)
        labeled_version = catalog.catalog_version(labeled)
        versions = [catalog.catalog_version(g) for g in other]
        old = good(client.post(path, json=body))["job_id"]
        wait_job(client, root, old)
        draft = dict(job_id=old, expected_head=None, individual=[], position="", excluded_ids=[], undo_ids=[])
        token = good(client.post(path + "/draft", json=draft))["token"]
        created = good(client.get(path + "/draft"))["created"]
    assert [catalog.catalog_version(g) for g in other] == versions
    assert catalog.catalog_version(labeled) != labeled_version
    current = good(client.post(path, json=body))["job_id"]
    assert current != old and good(client.post(path, json=body))["job_id"] == current
    result = wait_job(client, root, current)
    assert bool(result["rings"]) == variable
    assert client.post(path + "/preview", json=dict(job_id=old, expected_head=None)).status_code == 409
    assert good(client.get(path + "/draft")) == {"token": token, "draft": None, "created": created}
    assert good(client.get(root))["project"]["head_id"] is None
