"""Exercise offline evidence validation with disposable reports and commands."""

import json
from pathlib import Path

import pytest

from scripts import delivery, policy, workflow


@pytest.mark.parametrize("mode", ["run", "collect"])
def test_workflow_requires_execution_of_pytest_body(tmp_path, mode):
    case = tmp_path / "test_example.py"
    case.write_text(
        "from pathlib import Path\n"
        "def test_example():\n"
        "    Path('body-ran').touch()\n",
        encoding="utf8",
    )
    cmd = [workflow.PY, "-m", "pytest", "-q", "-ra", str(case)]
    if mode == "collect":
        cmd.append("--collect-only")
    result = workflow.execute("example", cmd, tmp_path, tmp_path)
    assert (tmp_path / "body-ran").exists() == (mode == "run")
    assert result["status"] == ("passed" if mode == "run" else "failed")
    assert (tmp_path / "example.log").is_file()


def test_pytest_listing_treats_skip_markers_inside_case_ids_as_text(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    case = tests / "test_example.py"
    case.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', [pytest.param(1, id='# todo 2')])\n"
        "def test_example(value):\n"
        "    assert value == 1\n",
        encoding="utf8",
    )
    targets = [case.relative_to(tmp_path).as_posix()]
    cmd = workflow.listing_command("example", workflow.pytest_command(tmp_path, "example", *targets), [])
    record = workflow.execute("example-cases", cmd, tmp_path, tmp_path, listing=True)
    body = workflow.passed_log(tmp_path, record, cmd, listing=True)
    assert workflow.pytest_collection(body, targets) == ["tests/test_example.py::test_example[# todo 2]"]


@pytest.mark.parametrize(
    "fault", [{"command": ["unrelated"]}, {"command": []}, {"exit": False},
              {"log": "other.log"}, {"status": "skipped"}],
)
def test_rehearsal_rejects_arbitrary_recovery_command(tmp_path, fault):
    lab = tmp_path / "lab-fixture"
    assets = tmp_path / "xlsx-wheels"
    commands = delivery.rehearsal_commands(tmp_path, lab)
    for name in ("package-baseline", "package-candidate"):
        commands[name].append(assets)
    steps = [fixture_step(tmp_path, name, commands[name]) for name in delivery.STEPS]
    steps[-1].update(fault)
    record = dict(
        steps=steps,
        lab=lab.name,
        wheel_source=str(assets),
        receipt=dict(hashes={r["log"]: r["sha256"] for r in steps}),
    )
    with pytest.raises(ValueError, match="Invalid evidence for recovery.log"):
        delivery.validate(record, tmp_path)


def fixture_step(folder, name, command, body="1 passed\n"):
    log = folder / (name + ".log")
    log.write_text(body, encoding="utf8")
    return dict(
        name=name,
        log=log.name,
        status="passed",
        exit=0,
        sha256=workflow.digest(log),
        command=list(map(str, command)),
    )


def xml_report(folder, name, case, *, counts=(1, 0), outcome=""):
    file = folder / (name + ".xml")
    tests, skipped = counts
    test_case = (
        f'<testcase name="test_case"><properties><property name="markush_nodeid" '
        f'value={json.dumps(case)}/></properties>{outcome}</testcase>'
    )
    file.write_text(
        f'<testsuites><testsuite tests="{tests}" errors="0" failures="0" skipped="{skipped}">'
        + (test_case if tests else "")
        + "</testsuite></testsuites>",
        encoding="utf8",
    )


@pytest.mark.parametrize("fault", ["list", "zero", "skipped", "wrong-test", "partial", "missing", "none"])
def test_pytest_evidence_rechecks_actual_cases_and_the_command(tmp_path, monkeypatch, fault):
    case = "tests/engineering/test_workflow_example.py"
    monkeypatch.setattr(workflow, "tree_paths", lambda _: [case])
    info = {"risk": "light", "steps": ["workflow"]}
    expected = workflow.commands(info, tmp_path, [case])["workflow"]
    command = [*expected, "--collect-only"] if fault == "list" else expected
    step = fixture_step(tmp_path, "workflow", command)
    node = case + "::test_case[1]"
    collected = [node, case + "::test_case[2]"] if fault == "partial" else [node]
    collection = "\n".join([*collected, f"{len(collected)} tests collected in 0.01s"])
    step["collection"] = fixture_step(
        tmp_path, "workflow-cases", workflow.listing_command("workflow", expected, []), collection,
    )
    if fault != "missing":
        xml_report(
            tmp_path, "workflow", "tests/unrelated.py::test_case[1]" if fault == "wrong-test" else node,
            counts=(0, 0) if fault == "zero" else (1, int(fault == "skipped")),
            outcome="<skipped/>" if fault == "skipped" else "",
        )
    report = dict(status="passed", plan=info, results=[step], files={})
    if fault != "missing":
        report["files"]["workflow.xml"] = workflow.digest(tmp_path / "workflow.xml")
    (tmp_path / "run.json").write_text(json.dumps(report), encoding="utf8")
    if fault == "none":
        assert policy.verified_run(tmp_path, info)
    else:
        with pytest.raises(ValueError):
            policy.verified_run(tmp_path, info)


@pytest.mark.parametrize("artifact", ("quality.json", "contracts.json"))
@pytest.mark.parametrize("fault", ("missing", "replaced"))
def test_policy_binds_original_frozen_files(tmp_path, monkeypatch, artifact, fault):
    case = "tests/engineering/test_workflow_example.py"
    monkeypatch.setattr(workflow, "tree_paths", lambda _: [case])
    info = {"risk": "normal", "steps": ["quality-base", "contracts-base", "quality-delta", "contracts-delta"]}
    commands = workflow.commands(info, tmp_path, [case])
    files = {}
    for name in ("quality.json", "contracts.json"):
        (tmp_path / name).write_text('{"fixture": true}', encoding="utf8")
        files[name] = workflow.digest(tmp_path / name)
    results = [fixture_step(tmp_path, name, command) for name, command in commands.items()]
    report = dict(status="passed", plan=info, results=results, files=files)
    (tmp_path / "run.json").write_text(json.dumps(report), encoding="utf8")
    assert policy.verified_run(tmp_path, info)
    if fault == "missing":
        (tmp_path / artifact).unlink()
    else:
        (tmp_path / artifact).write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="Missing or modified test evidence"):
        policy.verified_run(tmp_path, info)


@pytest.mark.parametrize("fault", ("list", "zero", "skip", "other", "added", "none"))
def test_browser_report_requires_expected_executed_case(tmp_path, monkeypatch, fault):
    case = "tests/engineering/test_workflow_example.py"
    monkeypatch.setattr(workflow, "tree_paths", lambda _: [case])
    info = {"risk": "core", "steps": ["contracts-base", "browser"]}
    commands = workflow.commands(info, tmp_path, [case])
    if fault == "list":
        commands["browser"].append("--list")
    spec_file = Path(workflow.BROWSER_SPEC).name
    stats = dict(expected=int(fault != "zero"), skipped=0, unexpected=0, flaky=0)
    test = dict(projectName="", expectedStatus="passed", status="expected", results=[{"status": "passed"}])
    if fault == "skip":
        test["results"][0]["status"] = "skipped"
    spec = dict(title="Unexpected" if fault == "other" else "Lock 012", tests=[] if fault == "zero" else [test])
    specs = [spec]
    listing = [dict(spec, title="Lock 012", tests=[dict(test, results=[])])]
    if fault == "added":
        specs.append(dict(spec, title="Lock 013"))
        listing.append(dict(listing[0], title="Lock 013"))
        stats["expected"] = 2
    browser = dict(stats=stats, errors=[], suites=[dict(file=spec_file, title=spec_file, specs=specs)])
    files = {"contracts.json": {"browser": [f"{spec_file} › Lock 012 ›  › passed"]}, "browser.json": browser}
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data), encoding="utf8")
    contract_step = fixture_step(tmp_path, "contracts-base", commands["contracts-base"])
    browser_step = fixture_step(
        tmp_path, "browser", commands["browser"], "2 passed\n" if fault == "added" else "1 passed\n"
    )
    browser_step["collection"] = fixture_step(
        tmp_path, "browser-cases", workflow.listing_command("browser", commands["browser"], []),
        json.dumps({"suites": [dict(file=spec_file, title=spec_file, specs=listing)]}),
    )
    results = [contract_step, browser_step]
    report = dict(results=results, files={name: workflow.digest(tmp_path / name) for name in files})
    if fault in {"added", "none"}:
        workflow.verify_evidence(tmp_path, info, report)
    else:
        with pytest.raises(ValueError):
            workflow.verify_evidence(tmp_path, info, report)

def test_frontend_quality_uses_plan_base_only_on_candidate(tmp_path):
    info = {"risk": "core", "base": "b" * 40, "steps": ["quality-base", "quality-delta"]}
    steps = workflow.commands(info, tmp_path, ["tests/engineering/test_workflow_execution.py"])
    assert steps["quality-delta"][-2:] == ["--source-base", info["base"]]
    assert "--source-base" not in steps["quality-base"]
