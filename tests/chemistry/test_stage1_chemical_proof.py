"""A successful rebuild alone cannot prove an X label or an unvisited combination."""
import json

import pytest

from markush import linked_r_graph, stage1_candidates, stage1_clause, stage1_scope
from markush.chemistry import identity, import_csv, molecule, normalize_markush_smiles, rebuild, rebuild_molecule
from markush.contracts import Revision
from markush.stage1_drawing import catalog
from markush.stage1_validation import VERSION, clean_stage1
from markush.storage import encode
from tests.support.stage_01 import project_client, save_rules
from tests.support.stage1_assessments import raw_snapshot
from tests.support.stage1_clause_audit import paragraphs, render, word
from tests.support.workflow import good


def x_group(core, value="CH", term="Cl[*:1]"):
    return dict(name="G", core=normalize_markush_smiles(core), x_sites=1, atom_choices={"X1": [value, "N"]},
                assignments={"A": ["X1=" + value, term]})


def draft(group):
    return Revision(batch_id="test", stage=1, title="X", groups=[group]).model_dump()


@pytest.mark.parametrize("core,smiles,hydrogens", [
    ("c1c[c:1]([*:1])ccc1", "Clc1ccccc1", 0),
    ("C[CH:1](C)[*:1]", "CC(C)Cl", 1),
    ("C[CH2:1][*:1]", "CCCl", 2),
    ("[CH3:1][*:1]", "CCl", 3),
])
def test_ch_counts_the_hydrogens_of_the_product_and_c_remains_an_element(core, smiles, hydrogens):
    records = import_csv(f"id,SMILES\nA,{smiles}\n".encode())
    carbon, = [a for a in molecule(smiles).GetAtoms() if a.GetAtomicNum() == 6
               and any(n.GetAtomicNum() == 17 for n in a.GetNeighbors())]
    assert carbon.GetTotalNumHs() == hydrogens
    for value in ("C", "CH"):
        group = x_group(core, value)
        formula = {k: group[k] for k in ("core", "x_sites", "atom_choices")}
        trial = catalog(dict(formula=formula, records=records, protected=[], history={}))
        rules = draft(group)
        result, _ = render(rules, records)
        text = paragraphs(word(rules, result))
        if value == "CH" and hydrogens != 1:
            assert not trial["auto"] and not trial["families"]
            assert "X1" in trial["pending"][0]["reason"] and "氢" in trial["pending"][0]["reason"]
            assert not result["verified_ids"] and not clean_stage1(result)
            assert not result["draft_scope"]["complete"]
            assert "待核对稿" in text and not any("程序核验通过" in p for p in text)
            assert any("X1" in p and "氢" in p and f"{hydrogens} 个" in p for p in text)
            assert "X1" in str(result["issues"]) and "氢" in str(result["issues"])
        else:
            assert trial["auto"]["A"] == group["assignments"]["A"]
            assert clean_stage1(result) and result["draft_scope"]["complete"]
            assert any(f"X1为{value}。" in p for p in text)


@pytest.mark.parametrize("isotope", ["", "2", "3"])
def test_explicit_h_on_a_port_is_counted_once_without_erasing_labeled_isotopes(isotope):
    core = "[*:1][c:1]1ccncc1"
    term = f"[{isotope}H][*:1]"
    choices = {"X1": ["C", "CH", "N"]}
    target = identity(molecule(f"[{isotope}H]c1ccncc1"))
    assert rebuild(core, ["X1=C", term], x_sites=1, atom_choices=choices) == target
    if isotope:
        with pytest.raises(ValueError, match="X1.*氢"):
            rebuild_molecule(core, ["X1=CH", term], x_sites=1, atom_choices=choices, trace=True)
    else:
        assert rebuild(core, ["X1=CH", term], x_sites=1, atom_choices=choices) == target


def test_ch_validation_follows_the_labeled_atom_through_linker_edits():
    # Removing the leading R dummies changes the X index. Both terms are explicit H-sensitive checks.
    core = "[*:2][*:1]O[c:1]1ccncc1"
    terms = ["R1=C([*:1])[*:3]", "R2=C[*:3]"]
    opts = {"X1": ["CH", "C", "N"]}
    assert rebuild(core, ["X1=C", *terms], x_sites=1, atom_choices=opts) == identity(molecule("CCOc1ccncc1"))
    with pytest.raises(ValueError, match="X1.*氢"):
        rebuild(core, ["X1=CH", *terms], x_sites=1, atom_choices=opts)


def test_wrong_ch_in_reviewed_legacy_draft_reopens_as_unverified_without_overwriting(project_client):
    client, project = project_client
    store = client.app.state.store
    data = b"id,SMILES\nA,Clc1ccccc1\n"
    batch = good(client.post(project + "/imports", files={"file": ("x.csv", data)}))["batch_id"]
    core = "c1c[c:1]([*:1])ccc1"
    revision, previous = save_rules(client, project, batch, [x_group(core, "C")])
    assert clean_stage1(previous)
    rules = json.loads(raw_snapshot(store, revision)[0])
    rules["groups"][0].update(x_group(core))
    previous["validation"]["version"] = VERSION - 1
    # Construct an old, previously accepted record only in the temporary fixture database.
    with store.connection(write=True) as db:
        db.execute("UPDATE revisions SET data=?, reviewed_at=created, reviewed_by=author WHERE id=?",
                   (encode(rules), revision))
        db.execute("UPDATE jobs SET result=? WHERE target=? AND kind='coverage'", (encode(previous), revision))
    original = raw_snapshot(store, revision)
    path = f"{project}/revisions/{revision}"
    for suffix in ("?preview_only=true", ""):
        detail = good(client.get(path + suffix))
        assessment = detail["stage1_assessment"]
        assert assessment["original"]["status"] == "verified"
        assert assessment["current"]["status"] == "needs_correction"
        assert not clean_stage1(detail["job"]["result"])
    trace = good(client.get(path + "/input-traces/2"))
    assert "X1" in str(trace) and "氢" in str(trace)
    response = client.get(path + "/word")
    assert response.status_code == 200
    text = paragraphs(response.content)
    assert "待核对稿" in text and not any("程序核验通过" in p for p in text)
    assert raw_snapshot(store, revision) == original


@pytest.mark.parametrize("exception", [RuntimeError, ValueError])
def test_unknown_cross_product_errors_do_not_certify_an_unchecked_domain(monkeypatch, exception):
    records = import_csv(b"id,SMILES\nA,FCCOC(=O)NC\nB,BrCCOC(=O)NCC\n")
    group = dict(name="S", core="[*:1]CCOC(=O)N[*:2]",
                 assignments={"A": ["F[*:1]", "C[*:2]"], "B": ["Br[*:1]", "CC[*:2]"]})
    rules = draft(group)
    control, _ = render(rules, records)
    assert control["draft_scope"]["complete"] and control["draft_scope"]["extra_count"] == 2
    original = stage1_scope.rebuild
    attempts = []

    def inject(core, parts, **kwargs):
        attempts.append(parts)
        if set(parts) in ({"F[*:1]", "CC[*:2]"}, {"Br[*:1]", "C[*:2]"}):
            raise exception("synthetic internal diagnostic")
        return original(core, parts, **kwargs)

    monkeypatch.setattr(stage1_scope, "rebuild", inject)
    result, content = render(rules, records)
    scope = result["draft_scope"]
    assert len(attempts) == 4
    assert not scope["complete"] and not clean_stage1(result)
    assert scope["covered_ids"] == ["A", "B"] and not scope["missing_ids"]
    claim, = scope["claim_checks"]
    for item in (claim, scope):
        assert item["attempted_combinations"] == 4 and item["checked_combinations"] == 2
        assert item["failed_combinations"] == 2 and item["excluded_combinations"] == 0
    text = paragraphs(word(rules, result))
    assert "待核对稿" in text and "成文范围尚未核完。" in text
    assert any("2 组" in p and "异常" in p for p in text)
    assert "synthetic internal diagnostic" not in str(scope) + str(text)
    # A failed computation spends the same budget as a successful computation.
    attempts.clear()
    limited = stage1_scope.audit_stage1_scope(records, rules, result["generated_smiles"], content=content, limit=3)
    assert len(attempts) == 3 and limited["failed_combinations"] == 1
    assert limited["checked_combinations"] == 2 and limited["stop_reasons"] == ["budget"]


def test_symmetric_nitrogens_remain_a_position_question_even_if_extent_is_known():
    group = dict(name="G", core="Fc1cnc[c:1]([*:1])c1", x_sites=1, atom_choices={"X1": ["C", "N"]},
                 assignments={"A": ["X1=C", "Cl[*:1]"], "B": ["X1=N", "[*:1]"]})
    result, _ = render(draft(group), import_csv(b"id,SMILES\nA,Fc1cncc(Cl)c1\nB,Fc1cncnc1\n"))
    assert result["draft_scope"]["complete"] and not clean_stage1(result)
    assert any(i["code"] == "mapping_ambiguous" and i["id"] == "B" for i in result["validation"]["issues"])


def vacancy_case():
    # Bromine distinguishes the two ring nitrogens, leaving only the vacancy constraint.
    group = dict(name="G", core="Fc1c(Br)nc[c:1]([*:1])c1", x_sites=1, atom_choices={"X1": ["C", "N"]},
                 assignments={"A": ["X1=C", "Cl[*:1]"], "B": ["X1=N", "[*:1]"]})
    return draft(group), import_csv(b"id,SMILES\nA,Fc1c(Br)ncc(Cl)c1\nB,Fc1c(Br)ncnc1\n")


def test_proven_chemical_exclusions_do_not_count_as_unknown_failures():
    rules, records = vacancy_case()
    result, _ = render(rules, records)
    assert clean_stage1(result)
    scope = result["draft_scope"]
    assert scope["complete"] and scope["checked_combinations"] == 4
    assert scope["excluded_combinations"] == 2 and scope["failed_combinations"] == 0


@pytest.mark.parametrize("exception", [RuntimeError, ValueError])
def test_unknown_error_cannot_be_used_as_a_vacancy_condition(monkeypatch, exception):
    rules, records = vacancy_case()
    original = stage1_clause.rebuild

    def inject(core, parts, **kwargs):
        if set(parts) == {"X1=N", "Cl[*:1]"}:
            raise exception("synthetic internal diagnostic")
        return original(core, parts, **kwargs)

    monkeypatch.setattr(stage1_clause, "rebuild", inject)
    result, body = render(rules, records)
    assert not result["draft_scope"]["complete"] and not clean_stage1(result)
    assert body["scope_definitions"][0]["applicability_review"]
    assert not body["scope_definitions"][0]["conditions"]


@pytest.mark.parametrize("exception", [RuntimeError, ValueError])
def test_one_unfinished_assignment_cannot_turn_its_alternative_into_a_unique_solution(monkeypatch, exception):
    # The two carbon choices both fit row A, while row B is nitrogen.
    group = dict(core="O=C(N[*:1])c1noc[cH:1]1", x_sites=1, atom_choices={"X1": ["CH", "C", "N"]})
    records = import_csv(b"id,SMILES\nA,CNC(=O)c1nocc1\nB,CNC(=O)c1nocn1\n")
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert set(auto) == {"B"} and len(pending["A"]["options"]) == 2
    original = stage1_candidates.rebuild

    def inject(core, parts, **kwargs):
        if "X1=CH" in parts:
            raise exception("synthetic internal diagnostic")
        return original(core, parts, **kwargs)

    monkeypatch.setattr(stage1_candidates, "rebuild", inject)
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert set(auto) == {"B"} and not pending["A"]["options"]
    assert "异常" in pending["A"]["reason"] and "synthetic" not in str(pending)


def test_choice_cap_is_per_distinct_verified_assignment(monkeypatch):
    records = import_csv(b"id,SMILES\nA,OCC\n")
    group = dict(core="O[*:1][*:2]")
    first = ["R1=[*:1]C[*:3]", "R2=C[*:3]"]
    other = ["R1=[*:1]-[*:3]", "R2=CC[*:3]"]
    # Two equivalent serializations of the same assignment must use one slot.
    def propose(*args, **kwargs):
        return {"groups": [{"assignments": {"A": terms}} for terms in candidates], "pending": []}

    monkeypatch.setattr(stage1_candidates, "decompose", propose)
    monkeypatch.setattr(stage1_candidates, "MAX_ROW_CHOICES", 1)
    candidates = [first, ["R2=[*:3]C", "R1=[*:3]C[*:1]"]]
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert set(auto) == {"A"} and not pending
    candidates.append(other)
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert not auto and not pending["A"]["options"] and "上限" in pending["A"]["reason"]


def test_duplicate_linked_cut_from_another_strategy_does_not_spend_a_second_slot(monkeypatch):
    group = dict(core="O[*:1][*:2]")
    records = import_csv(b"id,SMILES\nA,OCC\n")
    row = dict(ids=["A"], sites=("R1", "R2"), original="CC[*:1]", reason="需确认",
               cuts=[("[*:1]C[*:3]", "C[*:3]")],
               optional_bond_cuts=[("[*:3]C[*:1]", "[*:3]C")])
    monkeypatch.setattr(stage1_candidates, "MAX_ROW_CHOICES", 1)
    monkeypatch.setattr(linked_r_graph, "chain_split_plan",
                        lambda *a, **kw: {"assignments": {}, "pending_groups": [row]})
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert not auto and len(pending["A"]["options"]) == 1
    row["optional_bond_cuts"] = [("[*:1]-[*:3]", "CC[*:3]")]
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert not auto and not pending["A"]["options"] and "上限" in pending["A"]["reason"]


def test_repeated_port_permutations_are_not_distinct_assignments(monkeypatch):
    group = dict(core=normalize_markush_smiles("CC([*:1])([*:2])N"))
    records = import_csv(b"id,SMILES\nA,CC(F)(F)N\nB,CC(F)(Cl)N\n", retain_unspecified=True)
    monkeypatch.setattr(stage1_candidates, "MAX_ROW_CHOICES", 1)
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert auto == {"A": ["F[*:1]", "F[*:2]"]}
    assert not pending["B"]["options"] and "上限" in pending["B"]["reason"]
    monkeypatch.setattr(stage1_candidates, "MAX_ROW_CHOICES", 2)
    auto, pending = stage1_candidates.solve_rows(group, records)
    assert set(auto) == {"A"} and len(pending["B"]["options"]) == 2
