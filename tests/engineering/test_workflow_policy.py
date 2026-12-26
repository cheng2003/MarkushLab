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
    git("config", "extensions.worktreeConfig", "true")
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
    bad = subprocess.run(
        ["git", "hook", "run", "pre-push", "--", "origin", "https://fixture.invalid/unapproved"],
        cwd=tmp_path,
        capture_output=True,
    )
    assert bad.returncode and b"Unapproved push destination" in bad.stderr
    assert git("rev-parse", "main") == old
    git("switch", "-c", "ad-hoc")
    git("commit", "--allow-empty", "-m", "fix(api): ok", fail=True)


def test_install_does_not_replace_existing_hooks(tmp_path):
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "extensions.worktreeConfig", "true"], cwd=tmp_path, check=True)
    existing = tmp_path / ".git/hooks/pre-commit"
    existing.write_text("personal")
    with pytest.raises(ValueError):
        policy.install(tmp_path)
    assert existing.read_text() == "personal"


def test_per_worktree_and_reinstall_recheck_every_hook(tmp_path, monkeypatch):
    import shutil

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-b", "main")
    git("config", "extensions.worktreeConfig", "false")
    with pytest.raises(ValueError, match="worktree"):
        policy.install(tmp_path)
    git("config", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "hooks"
    shutil.copytree(policy.HOOKS, hooks)
    monkeypatch.setattr(policy, "HOOKS", hooks)
    policy.install(tmp_path)
    policy.install(tmp_path)
    (hooks / "pre-push").unlink()
    with pytest.raises(ValueError, match="Missing"):
        policy.install(tmp_path)


def test_push_authorization_binds_real_destination_and_fast_forward(monkeypatch):
    ref = "refs/heads/fix/task"
    head = "b" * 40
    new = "0" * 40
    url = "https://fixture.invalid/approved"
    monkeypatch.setenv("MARKUSH_APPROVED_URL", url)
    monkeypatch.setenv("MARKUSH_APPROVED_PUSH", head)

    def check(remote="origin", actual=url, old=new):
        policy.check_push(remote, actual, [f"{ref} {head} {ref} {old}"], "fix/task", head)

    check()
    for kw in [dict(remote="elsewhere"), dict(actual=url + "-wrong"), dict(old="bad")]:
        with pytest.raises(ValueError):
            check(**kw)

    def reject(*args):
        assert args == ("merge-base", "--is-ancestor", "a" * 40, head)
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(policy.workflow, "git", reject)
    with pytest.raises(subprocess.CalledProcessError):
        check(old="a" * 40)


@pytest.mark.parametrize("path", ["Datasets/fixture.txt", "app/.ENV", "instance/demo", "token.clixml"])
def test_private_file_removed_before_tip_still_blocks(tmp_path, monkeypatch, path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path).decode().strip()

    git("init", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "core.hooksPath", "unused")
    git("commit", "--allow-empty", "-m", "base")
    git("switch", "-c", "fix/demo")
    file = tmp_path / path
    file.parent.mkdir(exist_ok=True)
    file.write_text("fixture")
    git("add", "-f", path)
    git("commit", "-m", "fix(task): transient")
    git("rm", path)
    (tmp_path / "README.md").write_text("net change")
    git("add", ".")
    git("commit", "-m", "fix(task): remove")
    monkeypatch.setattr(policy.workflow, "ROOT", tmp_path)
    info = policy.workflow.plan("main")
    assert info["changes"]["committed"] == ["README.md"]
    with pytest.raises(ValueError, match="Private"):
        policy.history(info, "fix/demo")
