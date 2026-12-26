"""Use a new Git directory, never a live remote, for hook integration tests."""

import subprocess

import pytest

from scripts import policy

VALID = """## 验收条件
正常输入已验证，拒绝无效输入
## 证据
合成用例全部通过，SHA 已核对
## 独立评审
已复查原始报告和修复
## 风险与回退
未发布，可保留原版本"""


@pytest.mark.parametrize(
    "branch,subject,body",
    [
        ("main", "feat(ui): add tests", VALID),
        ("anything", "feat(ui): add tests", VALID),
        ("feat/demo", "WIP", VALID),
        ("feat/demo", "fix(api): ", VALID),
        ("feat/demo", "fix(api): ok", ""),
        ("feat/demo", "fix(api): ok", VALID.replace("未发布，可保留原版本", "<!-- todo -->")),
    ],
)
def test_reject_noncompliant_pr(branch, subject, body):
    with pytest.raises(ValueError):
        policy.conventions(branch, [subject], body)


def test_example_passes_but_empty_template_does_not():
    policy.conventions("fix/intent", ["fix(api): preserve consent"], VALID)
    with pytest.raises(ValueError):
        policy.conventions(
            "fix/intent",
            ["fix(api): preserve consent"],
            (policy.ROOT / ".github/pull_request_template.md").read_text(encoding="utf8"),
        )


def test_ci_stays_opt_in_read_only_and_runs_same_checks():
    source = (policy.ROOT / ".github/workflows/verify.yml").read_text(encoding="utf8")
    assert source.index("if: vars.MARKUSH_ENABLE_CI == '1'") < source.index("actions/checkout")
    for token in [
        "contents: read",
        "persist-credentials: false",
        "!/datasets/",
        "scripts.policy ci",
        "scripts.workflow run",
    ]:
        assert token in source
    for token in ["pull_request_target", "upload-artifact", "secrets.", "contents: write", "git push"]:
        assert token not in source


def test_git_hooks_protect_main_and_messages(tmp_path):
    def git(*args, fail=False, data=None):
        proc = subprocess.run(["git", *args], input=data, capture_output=True, cwd=tmp_path)
        assert bool(proc.returncode) == fail, proc.stderr
        return proc.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Fixture")
    git("commit", "--allow-empty", "-m", "fixture")
    old = git("rev-parse", "main")
    policy.install(tmp_path)
    git("commit", "--allow-empty", "-m", "fix(api): no", fail=True)
    git("commit", "--allow-empty", "--no-verify", "-m", "bypass", fail=True)
    git("switch", "-c", "fix/synthetic")
    git("commit", "--allow-empty", "-m", "wip", fail=True)
    git("commit", "--allow-empty", "-m", "fix(api): synthetic")
    git("update-ref", "refs/heads/main", "HEAD", fail=True)
    git("hook", "run", "pre-push", fail=True)
    assert git("rev-parse", "main") == old
    git("switch", "-c", "ad-hoc")
    git("commit", "--allow-empty", "-m", "fix(api): ok", fail=True)


def test_install_does_not_replace_existing_hooks(tmp_path):
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True)
    existing = tmp_path / ".git/hooks/pre-commit"
    existing.write_text("personal")
    with pytest.raises(ValueError):
        policy.install(tmp_path)
    assert existing.read_text() == "personal"
