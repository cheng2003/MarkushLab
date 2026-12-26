"""Synthetic role records only. Production decisions require the original independent replies."""

import copy

import pytest

from scripts import reviews as cr

ISSUE = dict(
    key="lock",
    location="review.py:3",
    trigger="batch",
    impact="overwrite",
    severity="P1",
    confidence="low",
    evidence="fixture 012",
    hard=False,
)


def example(risk="normal"):
    request = cr.request(dict(head="a" * 40, base="b" * 40, risk=risk), ["owner", "author"])
    reports = {
        role: dict(
            role=role,
            reviewer="agent-" + role,
            head=request["head"],
            request=cr.identity(request),
            evidence="read actual diff and test",
            findings=[],
            rechecks=[],
        )
        for role in request["roles"]
    }
    return request, reports


def test_required_roles_and_unavailable():
    for risk, n in [("light", 1), ("normal", 2), ("core", 3)]:
        req, reports = example(risk)
        assert len(reports) == n
        assert cr.evaluate(req, reports)["passed"]
        reports.pop(next(iter(reports)))
        with pytest.raises(ValueError):
            cr.evaluate(req, reports)


@pytest.mark.parametrize(
    "field,value",
    [
        ("head", "old"),
        ("request", "stale"),
        ("role", "business"),
        ("reviewer", "author"),
        ("reviewer", " OWNER "),
        ("reviewer", "AGENT-BUSINESS"),
        ("evidence", "  "),
        ("findings", None),
    ],
)
def test_no_self_review_duplicate_or_wrong_version(field, value):
    req, reports = example()
    reports["architecture"][field] = value
    with pytest.raises(ValueError):
        cr.evaluate(req, reports)


@pytest.mark.parametrize(
    "level,hard,allowed",
    [
        ("P0", False, False),
        ("P1", False, False),
        ("P2", True, False),
        ("P2", False, True),
        ("P3", False, True),
    ],
)
def test_severity_and_dedup_keep_strongest(level, hard, allowed):
    req, reports = example()
    reports["architecture"]["findings"] = [dict(ISSUE, severity="P3")]
    reports["business"]["findings"] = [dict(ISSUE, severity=level, hard=hard)]
    result = cr.evaluate(req, reports)
    assert result["passed"] is allowed
    assert list(result["issues"]) == ["lock"]
    assert len(result["issues"]["lock"]) == 2


@pytest.mark.parametrize("field", list(ISSUE))
def test_no_incomplete_finding(field):
    req, reports = example()
    bad = copy.copy(ISSUE)
    del bad[field]
    reports["business"]["findings"] = [bad]
    with pytest.raises(ValueError):
        cr.evaluate(req, reports)


def test_fix_requires_new_head_and_independent_retest():
    req, reports = example()
    reports["business"]["findings"] = [ISSUE]
    old = cr.evaluate(req, reports)
    assert not old["passed"]
    with pytest.raises(ValueError):
        cr.request(req, req["authors"], old)
    new = cr.request(dict(req, head="c" * 40), req["authors"], old)
    reports["business"]["findings"] = []
    for report in reports.values():
        report.update(head=new["head"], request=cr.identity(new))
    assert not cr.evaluate(new, reports)["passed"]
    reports["business"]["rechecks"] = [dict(key="lock", fix="skip locked", evidence="012 stayed locked")]
    assert cr.evaluate(new, reports)["passed"]


@pytest.mark.parametrize(
    "source",
    [
        '{"findings":[{"severity":"P0"}],"findings":[]}',
        '{"findings":[{"severity":"P0","severity":"P3"}]}',
        '{"findings":[{"hard":true,"hard":false}]}',
    ],
)
def test_duplicate_fields_rejected_at_any_depth(tmp_path, source):
    path = tmp_path / "role.json"
    path.write_text(source, encoding="utf8")
    with pytest.raises(ValueError, match="Duplicate"):
        cr.read(path)


def test_cannot_drop_extra_blocker_on_check_or_repair(tmp_path):
    import json

    req, reports = example()
    for name, data in {"request": req, **reports}.items():
        (tmp_path / (name + ".json")).write_text(json.dumps(data), encoding="utf8")
    assert cr.inspect(tmp_path)["passed"]
    extra = dict(
        reports["architecture"], role="data", reviewer="other", findings=[dict(ISSUE, severity="P0")]
    )
    (tmp_path / "data.json").write_text(json.dumps(extra), encoding="utf8")
    with pytest.raises(ValueError, match="Unexpected"):
        cr.inspect(tmp_path)
    with pytest.raises(ValueError, match="Unexpected"):
        cr.request(dict(req, head="d" * 40), req["authors"], cr.inspect(tmp_path))


@pytest.mark.parametrize("damage", ["missing", "rewritten", "lost-key", "cycle", "stale-base"])
def test_repair_replays_original_rounds(tmp_path, monkeypatch, damage):
    import json

    old, reports = example()
    reports["business"]["findings"] = [ISSUE]
    initial = tmp_path / "first"
    initial.mkdir()
    for name, data in {"request": old, **reports}.items():
        (initial / (name + ".json")).write_text(json.dumps(data), encoding="utf8")
    plan = dict(old, head="c" * 40)
    monkeypatch.setattr(cr.workflow, "plan", lambda base: plan)
    monkeypatch.setattr(cr.workflow, "ready", lambda p: None)
    monkeypatch.setattr(cr.workflow, "git", lambda *args: "scripts/reviews.py" if args[0] == "diff" else "")
    current = tmp_path / "repair"
    monkeypatch.setattr("sys.argv", [
        "reviews", "prepare", str(current), "--base", old["base"], "--authors", "repairer",
        "--previous", str(initial),
    ])
    cr.main()
    req = cr.read(current / "request.json")

    def write():
        (current / "request.json").write_text(json.dumps(req), encoding="utf8")
        for role, report in reports.items():
            retest = [dict(key="lock", fix="preserve", evidence="012")] if role in req["pending"] else []
            data = dict(report, head=plan["head"], request=cr.identity(req), findings=[], rechecks=retest)
            (current / (role + ".json")).write_text(json.dumps(data), encoding="utf8")

    write()
    assert cr.inspect(current, plan)["passed"]
    source = initial / "business.json"
    if damage == "missing":
        source.unlink()
    elif damage == "rewritten":
        source.write_text(json.dumps(dict(reports["business"], evidence="changed")), encoding="utf8")
    elif damage == "lost-key":
        req["pending"] = {}
    elif damage == "cycle":
        req["previous_folder"] = "."
    else:
        req["base"] = "f" * 40
    write()
    with pytest.raises(ValueError):
        cr.inspect(current)
