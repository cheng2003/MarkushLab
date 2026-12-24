"""Only synthetic rows and a scripted, in-process SDK substitute are used."""
import json
from types import SimpleNamespace

import pytest

from markush import stage1_assist as assist
from markush import workbuddy_sdk as sdk
from markush.chemistry import import_csv
from markush.layout_sampling import representative_smiles


CORE = {"core": "N#Cc1ccc([*:1])cc1"}
REJECT = {"core": "c1c([*:1])cc([*:1])cc1"}


def rows(*smiles):
    csv = "id,SMILES\n" + "\n".join(f"PRIVATE-{i},{s}" for i, s in enumerate(smiles))
    return import_csv(csv.encode(), retain_unspecified=True)


@pytest.fixture
def records():
    return rows("N#Cc1ccc(F)cc1", "N#Cc1ccc(Br)cc1", "N#Cc1ccc(F)cc1")


@pytest.fixture(autouse=True)
def model(monkeypatch):
    mock = SimpleNamespace(replies=[], calls=[], progress=[])

    def complete(prompt, **options):
        mock.calls.append((prompt, options))
        options["on_wait"](3)
        assert mock.replies, "unexpected model request"
        reply = mock.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return (reply if isinstance(reply, str) else json.dumps(reply),
                {"queue_ms": 33, "init_wait_ms": 7, "model_ms": 56, "usage": {"private": 5},
                 "path": "secret/file", "noisy_error": "sensitive text"})

    monkeypatch.setattr(assist, "available", lambda: True)
    monkeypatch.setattr(sdk, "complete", complete)
    return mock


def run(model, records, **options):
    return assist.refine(records, lambda text, **kw: model.progress.append((text, kw)), **options)


def split_prompt(prompt):
    instructions, sample = prompt.split("\nSMILES\n")
    return json.loads(instructions.splitlines()[-1]), sample.splitlines()


def test_refine_146_rows_including_an_omitted_counterexample(model):
    def variant(n, m):
        return "N#Cc1ccc(" + "C"*n + "O" + "C"*m + "C(=O)N2CCC(C)CC2)cc1"

    # One unique structure has a shorter linker, but a comparable overall size.
    # Its local circular fingerprints overlap with the longer linkers.
    series = [variant(i, j) for i in range(7, 19) for j in range(1, 13)]
    records = rows(*series, variant(6, 10), series[0])
    for row in records:
        row.update(raw="original", project="secret", path=r"D:\draft\input.csv")
    samples, count = representative_smiles(records[::-1], True)
    assert count == 145 and len(set(samples)) == len(samples) == 24
    assert records[-2]["key"] not in samples
    instruction = "保留完整环，尽量减少 R 位"
    model.replies = [{"core": "N#Cc1ccc(CCCCCCC[*:1])cc1"}, CORE]
    result = run(model, records, instruction=instruction)

    assert result["status"] == "verified"
    assert result["check"] == {"verified": 146, "missing": 0, "extra": 0, "stereo_warnings": 0}
    assert set(result["group"]["assignments"]) == {r["id"] for r in records}
    stats = result["model_call"]
    assert stats == {
        "model": assist.MODEL, "compact": True, "input_count": 146, "unique_count": 145, "sample_count": 24,
        "attempts": 2, "correction_code": "attachment_mismatch", "queue_ms": 66, "init_wait_ms": 14,
        "model_ms": 112, "elapsed_ms": stats["elapsed_ms"],
    }
    assert len(model.calls) == 2 and any("146" in text for text, _ in model.progress)
    for i, (prompt, options) in enumerate(model.calls):
        assert not any(s in prompt for s in ("PRIVATE-", "secret", "original", "input.csv", records[-2]["key"]))
        request, payload = split_prompt(prompt)
        assert payload == samples and request["structure_preference"] == instruction
        assert ("correction" in request) == bool(i)
        if i:
            assert request["correction"]["code"] == "attachment_mismatch"
        assert options["timeout"] == 240 and options["deadline"] == model.calls[0][1]["deadline"]
        assert options["priority"] == sdk.PRIORITY_USER_JOB and options["retries"] == 0
        assert options["model"] == assist.MODEL and options["profile"] == "layout"
        assert options.get("thinking") is None


def test_compact_keeps_ring_and_size_extremes():
    records = rows("CC", *("C"*i for i in range(3, 33)), "C1CCCCCCCCCCC1")
    samples, _ = representative_smiles(records, True)
    assert {records[i]["key"] for i in (0, -1, -2)} <= set(samples)


@pytest.mark.parametrize("compact", [False, True])
def test_refine_keeps_duplicate_verification_and_shares_no_identifiers(model, records, compact):
    model.replies = [CORE]
    result = run(model, records, compact=compact)
    assert result["check"]["verified"] == len(records)
    (prompt, _), = model.calls
    keys = [row["key"] for row in records]
    assert split_prompt(prompt)[1] == (sorted(set(keys)) if compact else keys)
    assert "PRIVATE-" not in prompt and result["model_call"]["correction_code"] is None


def test_refine_preserves_ring_with_x_and_noncontiguous_bridge(model):
    ring = rows(*(x + "c1ccc(C(=O)N2CCCCCC" + y + "CCCCCC2)cc1" for x in ("F", "Cl", "Br") for y in ("N", "O")))
    bridge = rows("Fc1ccc(Cc2ccccn2)cc1", "Fc1ccc(CCc2ccccn2)cc1", "Fc1ccc(COCc2ccccn2)cc1")
    model.replies = [
        {"core": "[*:1]c1ccc(C(=O)N2CCCCCC[O:1]CCCCCC2)cc1", "x_sites": 1, "atom_choices": {"X1": ["N", "O"]}},
        {"core": "Fc1ccc([*:1])cc1.[*:2]c1ccccn1"},
    ]
    result = run(model, ring, instruction="保留大环，环内 O/NH 变化用 X1 表示")
    assert result["check"]["verified"] == 6 and result["group"]["x_sites"] == 1
    result = run(model, bridge, instruction="保留桥链两侧的环，分别标记端点")
    assert result["check"]["verified"] == 3 and "." in result["group"]["core"]


@pytest.mark.parametrize("structures,core,reason", [
    (("Fc1ccc(Cl)cc1", "Fc1ccc(Br)cc1"), "[*:1]c1ccc([*:2])cc1", "ambiguous_attachment"),
    (("N#Cc1ccc([C@H](F)Cl)cc1", "N#Cc1ccc([C@@H](F)Br)cc1"), "N#Cc1ccc([C@H](F)[*:1])cc1", "attachment_mismatch"),
])
def test_refine_does_not_accept_ambiguous_mapping_or_wrong_chirality(model, structures, core, reason):
    model.replies = [{"core": core}] * 2
    result = run(model, rows(*structures))
    assert len(model.calls) == 2 and result["status"] == "no_candidate"
    assert result["diagnostic"]["code"] == result["model_call"]["correction_code"] == reason
    assert "group" not in result


@pytest.mark.parametrize("preference", [None, "x"*301, "项目名：secret", "调整 private-2 中的环",
                                        r"读取 D:\file", "查看 https://example.org", "参考 test@example.org"])
def test_refine_rejects_unsafe_instructions_locally(model, records, preference):
    with pytest.raises(ValueError):
        run(model, records, instruction=preference)
    assert not model.calls


def test_rejects_invalid_or_unnecessary_requests_before_transmission(model, records, monkeypatch):
    with pytest.raises(ValueError):
        run(model, records, compact="false")
    for batch in (records[:1], [records[0], records[2]], [records[0], records[0], records[1]],
                  [{**records[0], "key": "CO |$metadata$|"}, records[1]],
                  [{**records[0], "problems": ["unspecified_stereo"]}, records[1]]):
        with pytest.raises(ValueError):
            run(model, batch)
    monkeypatch.setattr(assist, "available", lambda: False)
    with pytest.raises(ValueError):
        run(model, records)
    assert not model.calls


@pytest.mark.parametrize("reply", [sdk.WorkBuddySDKError("连接超时"), "not json", '{"core":"CC","core":"CO"}',
                                   {"core": "CCC", "assignments": {}}, {"core": "CCC |$metadata$|"},
                                   {"core": "CCC", "atom_choices": {"X1": ["free form"]}}])
def test_refine_never_replays_transport_or_format_failures(model, records, reply):
    model.replies = [reply]
    with pytest.raises(ValueError):
        run(model, records)
    assert len(model.calls) == 1


@pytest.mark.parametrize("reply", [{}, {"core": "C1CC"}])
def test_refine_does_not_retry_abstention_or_unparsable_smiles(model, records, reply):
    model.replies = [reply]
    assert run(model, records)["status"] == "no_candidate"
    assert len(model.calls) == 1


def test_refine_checks_authorization_before_correction(model, records):
    model.replies = [REJECT]
    authorized = iter([True, False])
    with pytest.raises(ValueError, match="已过期"):
        run(model, records, before_send=lambda: next(authorized))
    assert len(model.calls) == 1


@pytest.mark.parametrize("remaining,status", [(-1, "search_limited"), (1, "no_candidate")])
def test_refine_observes_one_shared_deadline(model, monkeypatch, records, remaining, status):
    started = assist.time.monotonic()
    now = lambda: started if not model.calls else started + 240 - remaining
    monkeypatch.setattr(assist, "time", SimpleNamespace(monotonic=now))
    model.replies = [REJECT]
    result = run(model, records)
    assert len(model.calls) == 1 and model.calls[0][1]["deadline"] == started + 240
    assert result["status"] == status


@pytest.mark.parametrize("reason", ["timeout", "match_limit"])
def test_incomplete_local_search_cannot_trigger_correction_or_acceptance(model, monkeypatch, records, reason):
    def limited(*args, diagnostics, **kwargs):
        diagnostics["reason"] = reason
        return {}

    monkeypatch.setattr(assist, "find_placements", limited)
    model.replies = [CORE]
    result = run(model, records)
    assert result["status"] == "search_limited" and result["diagnostic"]["reason"] == reason
    assert len(model.calls) == 1 and "group" not in result


@pytest.mark.parametrize("error", [assist.CandidateSearchLimit, assist.ReconstructionUncertain, RuntimeError])
def test_internal_validation_failure_never_triggers_correction(model, monkeypatch, records, error):
    def failed(*args, **kwargs):
        raise error("sensitive debug text")

    monkeypatch.setattr(assist, "rebuild", failed)
    model.replies = [CORE]
    result = run(model, records)
    assert result["status"] != "verified" and "sensitive" not in str(result)
    assert len(model.calls) == 1 and "group" not in result
