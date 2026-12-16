"""Stage 1 must prove each clause using the text and drawings actually exported."""
from copy import deepcopy
import io
import json
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml.ns import qn
from lxml import etree

from markush import export, stage1_clause
from markush.chemistry import import_csv
from markush.contracts import Revision
from markush.stage1_scope import audit_stage1_scope
from markush.stage1_text import APPLICABILITY_INTRO, COMBINATION_LIMIT_INTRO
from markush.stage1_validation import clean_stage1, current_validation
from markush.storage import encode
from markush.work import calculate
from test_stage_01 import project_client
from test_stage1_assessments import raw_snapshot, sample
from test_workflow import good

DATA = b"id,SMILES\nA,ClCCOC(=O)NC\nB,ClCCOC(=O)NCC\nC,ICCOC(=O)NC\nD,ICCOC(=O)NCC\n"
PAIRS = {"A":["Cl[*:1]", "C[*:2]"], "B":["Cl[*:1]", "CC[*:2]"],
         "C":["I[*:1]", "C[*:2]"], "D":["I[*:1]", "CC[*:2]"]}


def paired(*children, write=False):
    group = dict(name="S", core="[*:1]CCOC(=O)N[*:2]", assignments=deepcopy(PAIRS))
    claims = [dict(id="base")]
    for index, (parent, keys) in enumerate(children, 2):
        combos = {"S":[PAIRS[k] for k in keys]} if keys is not None else {}
        claims.append(dict(id=str(index), parent=parent, combinations=combos))
    return Revision(batch_id="test", stage=1, title="配对", groups=[group],
                    claims=claims, write_combination_limits=write).model_dump()


def render(rules, rows=None):
    records = import_csv(DATA) if rows is None else rows
    result = calculate(records, rules, [], lambda _:None)
    body = export.stage1_claim_body(rules, export.stage1_draft(rules), include_scope=True)
    return result, body


def word(rules, result):
    return export.draft_docx({"name":"probe"}, {"id":"saved","stage":1,"reviewed_at":None}, rules, result, [])


def paragraphs(data):
    return [p.text for p in Document(io.BytesIO(data)).paragraphs]


@pytest.mark.parametrize("write", [False, True])
def test_mutually_exclusive_children_are_not_merged_in_text_or_scope(write):
    rules = paired(("base","AD"), ("base","BC"), ("2",None), ("4","A"), write=write)
    result, body = render(rules)
    assert clean_stage1(result)
    checks = result["draft_scope"]["claim_checks"]
    assert [c["matched_count"] for c in checks] == [4,2,2,2,1]
    assert [c["claim_id"] for c in checks] == ["base","2","3","4","5"]
    assert [c["number"] for c in checks if c["limited_groups"]] == ([1,2,3,4,5] if write else [2,3,4])
    assert all(c["complete"] and not c["extra_count"] for c in checks)
    text = paragraphs(word(rules, result))
    def choices(claim):
        return [p["text"] for p in body["body"] if p.get("claim_id")==claim and p.get("role")=="choice"]
    assert choices("2")==choices("4")==["1）R1为氯，R2为甲基。","2）R1为碘，R2为乙基。"]
    assert choices("3")==["1）R1为氯，R2为乙基。","2）R1为碘，R2为甲基。"]
    assert [line for line in text if line.startswith(("1）","2）"))] == [
        line for c in ("base","2","3","4","5") for line in choices(c)]
    assert text[1:3] == ["待核对稿","程序核验通过。尚未人工确认。"]


@pytest.mark.parametrize("rows", ["AB","AC","BD","CD","A","ABCD"])
def test_rectangular_filters_keep_per_site_layout(rows):
    result, body = render(paired(("base",rows)))
    assert clean_stage1(result)
    assert not any(p.get("text")==COMBINATION_LIMIT_INTRO for p in body["body"])


def test_even_an_extra_in_the_parent_is_an_extra_in_a_child():
    rules = paired(("base","AD"),("base","BC"))
    result, body = render(rules)
    # Independently exercise the checker with a lost restriction. The union
    # of all input and parent products is unchanged.
    body["scope_definitions"][1]["combination_limits"] = None
    scope = audit_stage1_scope(import_csv(DATA),rules,result["generated_smiles"],content=body,
                               claim_ranges=result["claim_ranges"])
    assert scope["covered_ids"]==list(PAIRS) and scope["complete"]
    assert [c["extra_count"] for c in scope["claim_checks"]] == [0,2,0]
    assert {x["claim_id"] for x in scope["extra_examples"]}=={"2"}
    assert {x["smiles"] for x in scope["extra_examples"]}==set(result["claim_ranges"][2]["structures"])
    result["draft_scope"]["claim_checks"][1]["extra_count"]=2
    assert not clean_stage1(result)
    del result["draft_scope"]["claim_checks"][1]
    assert not current_validation(result)


def test_open_child_or_exhausted_budget_never_certifies_the_draft():
    rules = paired(("base","AC"))
    rules["claims"][1]["text"]="另有限定"
    result,_ = render(rules)
    scope = result["draft_scope"]
    assert scope["covered_ids"]==list(PAIRS)
    assert not clean_stage1(result) and not scope["claim_checks"][1]["complete"]
    assert "自由文字" in str(scope["review"])
    rules = paired(("base","AD"))
    result,body = render(rules)
    scope = audit_stage1_scope(import_csv(DATA),rules,result["generated_smiles"],limit=4,
                               content=body,claim_ranges=result["claim_ranges"])
    assert scope["work_limited"] and not scope["complete"] and scope["covered_ids"]==list(PAIRS)
    assert scope["claim_checks"][1]["checked_combinations"]==0


def test_absence_can_depend_on_a_remote_atom_without_restricting_independent_oxygen_or_sulfur(monkeypatch):
    group = dict(name="S", core="CN1CCN(C(c2c(Cl)[c:2]3ccccc3n2[*:1])=[S:1])CC1", x_sites=2,
                 atom_choices={"X1":["O","S"],"X2":["C","N"]}, assignments={
                     "A":["C[*:1]","X1=O","X2=C"],"B":["[*:1]","X1=S","X2=N"]})
    records = import_csv(b"id,SMILES\nA,CN1CCN(C(=O)c2c(Cl)c3ccccc3n2C)CC1\nB,CN1CCN(C(=S)c2c(Cl)n3ccccc3n2)CC1\n")
    rules = Revision(batch_id="test",stage=1,title="X",groups=[group]).model_dump()
    result, body = render(rules,records)
    conditions = [p["text"] for p in body["body"] if p.get("fragment_edit",{}).get("read_only")]
    assert conditions == [APPLICABILITY_INTRO,"1）X2为C，R1为甲基。","2）X2为N，R1为无取代基。"]
    check, = result["draft_scope"]["claim_checks"]
    assert check["conditional_groups"]==["S"] and not check["limited_groups"]
    assert check["extra_count"]==2 and result["validation"]["status"]=="expanded"
    assert result["draft_scope"]["complete"] and not clean_stage1(result)
    monkeypatch.setattr(stage1_clause,"MAX_APPLICABILITY_TRIALS",2)
    limited, content = render(rules,records)
    assert not clean_stage1(limited) and not limited["draft_scope"]["complete"]
    assert "适用条件超过核算上限" in str(limited["draft_scope"]["review"])
    assert "芳香氮" in str(content["body"]) and not any("须为N" in p.get("text","") for p in content["body"])
    lines = paragraphs(word(rules,limited))
    assert "待核对稿" in lines and "成文范围尚未核完。" in lines
    assert any("适用条件超过核算上限" in line for line in lines)


def test_excluding_unrelated_pendant_branches_preserves_unobserved_combinations(monkeypatch):
    # The independent C/N choice can retain a free methyl/ethyl column.
    g = dict(name="S", core="O=C(N[*:3])c1c(OC)cnc[c:1]1[*:7]", x_sites=1,
             atom_choices={"X1":["C","N"]}, assignments={
                 "A":["X1=N","[*:7]","C[*:3]"],"B":["X1=C","Cl[*:7]","CC[*:3]"]})
    records=import_csv(b"id,SMILES\nA,CNC(=O)c1c(OC)cncn1\nB,CCNC(=O)c1c(OC)cncc1Cl\n")
    rules=Revision(batch_id="b",stage=1,title="自由列",groups=[g]).model_dump()
    monkeypatch.setattr(stage1_clause,"MAX_APPLICABILITY_TRIALS",4)
    result,body=render(rules,records)
    choices=[b["text"] for b in body["body"] if b.get("role")=="choice"]
    assert len(choices)==2 and all("R3" not in p and "R7" in p for p in choices)
    assert result["draft_scope"]["complete"] and len(result["draft_scope"]["extra_examples"])==2
    assert result["validation"]["status"]=="expanded"
    monkeypatch.setattr(stage1_clause,"MAX_APPLICABILITY_TRIALS",1)
    result,body=render(rules,records)
    assert "当R7不存在时，X1须为N。" in [b.get("text") for b in body["body"]]
    assert not result["draft_scope"]["complete"] and not clean_stage1(result)
    assert result["draft_scope"]["covered_ids"]==["A","B"]


@pytest.mark.parametrize("target", ["site","pair","direction"])
def test_words_are_read_back_even_when_internal_terms_look_right(monkeypatch,target):
    rules = paired(("base","AD"))
    function = "combination_limit_content" if target=="pair" else "site_definition_paragraphs"
    original = getattr(export,function)
    def changed(*args,**kwargs):
        output = original(*args,**kwargs)
        if target=="pair":
            output[0][1]["text"]="1）R1为氯，R2为乙基。"
        elif target=="site":
            output[0]["text"]="在一些实施方案中，R1选自氯或氟。"
        else:
            output[0]["text"]=output[0]["text"].replace("R1","R99")
        return output
    monkeypatch.setattr(export,function,changed)
    result,body = render(rules)
    assert not body["text_audit"]["ok"] and not clean_stage1(result)
    assert not result["validation"]["checks"]["fragments"]


def test_same_count_different_clauses_cannot_reuse_a_clean_result():
    rules = paired(("base","AD"),("base","BC"))
    result,_ = render(rules)
    assert clean_stage1(result)
    with pytest.raises(export.DraftRenderingError,match="核验时不同"):
        word(paired(("base","BC"),("base","AD")),result)


@pytest.mark.parametrize("mode",["words","media","relation"])
def test_detects_corruption_after_the_document_is_serialized(monkeypatch,mode):
    from docx.document import Document as WordDocument
    rules=paired(("base","AD"))
    result,_=render(rules)
    save=WordDocument.save
    def damage(doc, dest):
        original=io.BytesIO()
        save(doc,original)
        with ZipFile(original) as source, ZipFile(dest,"w") as out:
            for name in source.namelist():
                raw=source.read(name)
                if mode=="words" and name=="word/document.xml":
                    root=etree.fromstring(raw)
                    last=list(root.iter(qn("w:t")))[-1]
                    last.text="调换配对。"
                    raw=etree.tostring(root)
                elif mode=="media" and name.startswith("word/media/"):
                    raw+=b"wrong-image"
                elif mode=="relation" and name=="word/_rels/document.xml.rels":
                    raw=raw.replace(b"media/image1.png",b"media/image9.png")
                out.writestr(name,raw)
    monkeypatch.setattr(WordDocument,"save",damage)
    with pytest.raises(export.DraftRenderingError,match="Word 正文"):
        word(rules,result)


def test_actual_review_requires_matching_saved_assessment_on_word_export(project_client):
    client,root=project_client
    revision,path=sample(client,root)
    store=client.app.state.store
    before=paragraphs(client.get(path+"/word").content)
    assert "程序核验通过。尚未人工确认。" in before
    digest=good(client.get(path))["stage1_assessment"]["current"]["result_digest"]
    good(client.post(path+"/review",json={"expected_result_digest":digest}))
    approved=paragraphs(client.get(path+"/word").content)
    assert "待核对稿" not in approved and "程序核验通过。人工已确认本次核验结果。" in approved
    _,raw=raw_snapshot(store,revision)
    historical=json.loads(raw)
    historical["validation"]["render_version"]-=1
    with store.connection(write=True) as db:
        db.execute("UPDATE jobs SET result=? WHERE kind='coverage' AND target=?",(encode(historical),revision))
    legacy=paragraphs(client.get(path+"/word").content)
    assert "待核对稿" in legacy and any("原审核记录" in p for p in legacy)
    assert raw_snapshot(store,revision)[1]==encode(historical)
