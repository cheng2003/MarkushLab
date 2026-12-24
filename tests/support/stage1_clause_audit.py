"""Shared stage1 clause audit fixtures and assertions."""
from copy import deepcopy
import io
from docx import Document
from markush import export
from markush.chemistry import import_csv
from markush.contracts import Revision
from markush.work import calculate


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
