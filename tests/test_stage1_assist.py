from markush import stage1_assist
from markush.chemistry import import_csv, rebuild


def rows_for(core, fragments):
    smiles = [rebuild(core, [fragment]) for fragment in fragments]
    body = "id,SMILES\n" + "\n".join(f"{index},{molecule}" for index, molecule in enumerate(smiles, 1))
    return import_csv(body.encode("utf-8"), retain_unspecified=True)


def test_model_candidate_with_an_attachment_to_aromatic_nitrogen():
    core = "c1ccn([*:1])c1"
    records = rows_for(core, ("C[*:1]", "CC[*:1]"))
    candidate = stage1_assist.CandidateLayout(core=core)
    result = stage1_assist.verify_layout(records, candidate)
    assert result["status"] == "verified"
    assert result["check"] == {"verified": 2, "missing": 0, "extra": 0, "stereo_warnings": 0}


def test_rejected_model_candidate_preserves_the_reason_and_layout(monkeypatch):
    candidate = stage1_assist.CandidateLayout(core="c1c([*:1])cc([*:1])cc1")
    monkeypatch.setattr(stage1_assist, "request_layout", lambda _: (candidate, {"model": stage1_assist.MODEL}))
    result = stage1_assist.suggest([], lambda *args, **kwargs: None)
    assert result["status"] == "no_candidate"
    assert result["diagnostic"] == {"code": "r_labels"}
    assert "编号出现多次" in result["message"]
    assert result["candidate_layout"]["core"] == candidate.core


def test_model_error_identifies_an_aromatic_variable_outside_a_ring(monkeypatch):
    candidate = stage1_assist.CandidateLayout(
        core="[*:1]c1ccc([cH:1])cc1", x_sites=1, atom_choices={"X1": ["CH", "N"]},
    )
    monkeypatch.setattr(stage1_assist, "request_layout", lambda _: (candidate, {"model": stage1_assist.MODEL}))
    result = stage1_assist.suggest([], lambda *args, **kwargs: None)
    assert result["diagnostic"]["code"] == "core_aromaticity"
    assert "环外的 X1" in result["message"]
