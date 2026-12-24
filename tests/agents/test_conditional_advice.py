"""A flat dictionary of fragment names cannot represent scoped instructions."""
import pytest

from markush import workbuddy_sdk as sdk
from markush.cut_preferences import needs_separate_choices, verify_interpretation
from tests.support.stage1_drawing import CORE, setup, start
from tests.support.stage_01 import project_client
from tests.support.workflow import good


@pytest.mark.parametrize("instruction",[
    "R17 若无连接基，R26 则为单键直连，R32 放末端。",
    "如果为支链才把甲基放 R17，其余情况保留原取值。",
    "含氧时用 R17，含氮时用 R26。",
    "只有靠近母核的碳饱和才留在 R17。",
    "中间为空就让 R26 直连。",
    "R17 为亚甲基，除编号 B 以外。",
    "一般 R26 为单键，B 例外。",
    "R26 不一定表示直连。",
    "R17 is a methylene only if the linker is saturated.",
    "Use a direct bond for R26 unless there is a bridge.",
])
def test_scoped_instruction_is_rejected_before_evaluating_flat_dictionary(instruction):
    with pytest.raises(ValueError):
        verify_interpretation({"R17":"亚甲基","R26":"单键直连","R32":"其余"},CORE,[],instruction)


def test_positive_concurrent_requirements_do_not_trigger_a_conditional_guard():
    assert not needs_separate_choices("按以下规则同时保留氮和甲基。")


def test_conditional_language_does_not_start_uniform_background_translation(project_client,monkeypatch,tmp_path):
    (tmp_path/"instance"/"auto-linked-chain-ai").touch()
    monkeypatch.setattr(sdk,"api_keys",lambda:[])
    monkeypatch.setattr(sdk,"available",lambda:True)
    monkeypatch.setattr(sdk,"complete",lambda *_a,**_k:pytest.fail("conditional instruction sent"))
    data=b"id,SMILES\nM,FC1=CC=CC(N2CCCCC2)=C1\nN,FC1=CC=CC(CN2CCCCC2)=C1\n"
    client,root,_,path=setup(project_client,data)
    body,t=start(client,root,path,core="Fc1cccc([*:5][*:8])c1")
    body["instruction"]="只有中间没有碳时才把 R5 写为单键，R8 是环。"
    prep=good(client.post(path+"/assist",json=body))
    assert prep["questions"] and not prep["follow_up"] and not prep["selections"]
    assert not prep["shared"] and "preview_id" not in prep
    report=good(client.post(path+"/compare",json=dict(body,family=t["families"][0]["key"],
                                                       interpret=True,use_model=True)))
    assert report["model_status"]=="needs_input" and not report["rounds"]
    assert not any(report.get(k) for k in ("interpretation","combined","preselected","selected"))
    assert good(client.get(root))["project"]["head_id"] is None

@pytest.mark.parametrize("site",["R26","中间段","第2位","第二段"])
def test_zero_atom_requirement_is_affirmative_and_must_be_preserved(site):
    text=f"第一段用亚甲基，{site}不占用任何原子，末段保留其余部分"
    assert not needs_separate_choices(text)
    assert needs_separate_choices("若无侧链，"+text)
    assert needs_separate_choices(f"{site}不占原子时用单键")
    for value in (None,"氢","亚甲基"):
        conditions={"R17":"亚甲基"}
        if value:
            conditions["R26"]=value
        with pytest.raises(ValueError):
            verify_interpretation(conditions,CORE,[],text)
    direct={"R17":"亚甲基","R26":"单键直连","R32":"其余"}
    assert verify_interpretation(direct,CORE,[],text)["conditions"]==direct
