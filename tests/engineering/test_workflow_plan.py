"""Real Git states, including changes invisible to a plain git diff."""

import subprocess

import pytest

from scripts import workflow as flow


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(flow, "ROOT", tmp_path)

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    git("config", "core.hooksPath", "unused")
    for name in ["README.md", "markush/api.py", "docs/DEVELOPMENT.md"]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("before")
    git("add", ".")
    git("commit", "-m", "baseline")
    git("switch", "-c", "test/plan")
    return tmp_path, git


def test_union_and_rename_both_sides(repo):
    path, git = repo
    git("mv", "markush/api.py", "docs/ARCHITECTURE.md")
    git("commit", "-m", "move")
    git("rm", "README.md")
    (path / "docs/DEVELOPMENT.md").write_text("edit")
    (path / "未知 新增").write_text("untracked")
    result = flow.plan("main")
    assert result["risk"] == "core"
    assert result["changes"] == {
        "committed": ["docs/ARCHITECTURE.md", "markush/api.py"],
        "staged": ["README.md"],
        "unstaged": ["docs/DEVELOPMENT.md"],
        "untracked": ["未知 新增"],
    }
    with pytest.raises(ValueError, match="clean"):
        flow.ready(result)


def test_staged_edit_cancelled_on_disk_is_still_visible(repo):
    path, git = repo
    file = path / "markush/api.py"
    file.write_text("staged")
    git("add", ".")
    file.write_text("before")
    changes = flow.plan("main")["changes"]
    assert changes["staged"] == changes["unstaged"] == ["markush/api.py"]


def test_empty_and_bad_base_cannot_pass(repo):
    with pytest.raises(ValueError):
        flow.ready(flow.plan("main"))
    with pytest.raises(subprocess.CalledProcessError):
        flow.plan("missing")


@pytest.mark.parametrize(
    "name,risk",
    [
        ("README.md", "light"),
        ("docs/DEPLOYMENT.md", "light"),
        ("scripts/workflow.py", "normal"),
        ("frontend/src/styles/base.css", "normal"),
        ("tests/engineering/test_workflow_plan.py", "normal"),
        ("markush/storage.py", "core"),
        ("docs/leak.csv", "core"),
        ("new.script", "core"),
        ("scripts/check_quality.py", "core"),
        (".github/workflows/verify.yml", "core"),
        ("frontend/src/app/Workbench.jsx", "core"),
    ],
)
def test_conservative_risk(name, risk):
    assert flow.risk_for([name, "README.md"]) == risk


def test_offline_and_no_reuse(repo, tmp_path_factory, monkeypatch):
    for name in [
        "MARKUSH_BROWSER_DATA",
        "OPENAI_API_KEY",
        "WORKBUDDY_API_KEY",
        "DEEPSEEK_TOKEN",
        "PYTEST_ADDOPTS",
        "NODE_OPTIONS",
        "GIT_DIR",
    ]:
        monkeypatch.setenv(name, "never-pass")
    env = flow.offline()
    assert "never-pass" not in env.values()
    assert env["MARKUSH_LOCAL_ONLY"] == "1"
    out = tmp_path_factory.mktemp("results") / "proof"
    flow.new_folder(out)
    with pytest.raises(FileExistsError):
        flow.new_folder(out)
    with pytest.raises(ValueError):
        flow.new_folder(flow.ROOT / "proof")


def test_failed_skipped_timeout_and_success_are_separate(tmp_path):
    for name, code, status in [
        ("failed", "raise SystemExit(3)", "failed"),
        ("skipped", "print('5 passed, 1 skipped')", "skipped"),
        ("timeout", "import time; time.sleep(10)", "timeout"),
        ("retry", "print('1 passed')", "passed"),
    ]:
        item = flow.execute(
            name, [flow.PY, "-c", code], tmp_path, tmp_path, timeout=0.2 if name == "timeout" else 8
        )
        assert item["status"] == status
        assert (tmp_path / (name + ".log")).is_file()
    assert len(list(tmp_path.glob("*.log"))) == 4


@pytest.mark.parametrize("mode,expected", [("todo", "skipped"), ("skip", "skipped"), ("test", "passed")])
def test_node_report_is_not_just_its_exit_code(tmp_path, mode, expected):
    script = f"require('node:test').{mode}('fixture', () => {{}})"
    result = flow.execute("node-case", ["node", "-e", script], tmp_path, tmp_path)
    assert result["exit"] == 0
    assert result["status"] == expected


@pytest.mark.parametrize(
    "summary,expected",
    [
        ("ℹ todo 1", "skipped"),
        ("ℹ skipped 3", "skipped"),
        ("# todo 2", "skipped"),
        ("ℹ skipped 0", "passed"),
        ("# todo 0", "passed"),
        ("3 passed", "passed"),
    ],
)
def test_report_summary(tmp_path, summary, expected):
    assert (
        flow.execute("summary", [flow.PY, "-c", f"print({summary!r})"], tmp_path, tmp_path)["status"]
        == expected
    )
