"""Select release sources without traversing development data or directory links."""
from pathlib import Path, PurePosixPath
import subprocess


def checked_path(root: Path, name: str) -> Path:
    """Validate *every* component, including symlinks and Windows junctions."""
    parts = PurePosixPath(name).parts
    if (not parts or "/".join(parts) != name or ".." in parts or "\\" in name
            or ":" in name or name.startswith("/")):
        raise ValueError(f"Invalid package path: {name}")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(f"Unexpected link in release sources: {name}")
    return path


def source_file(root: Path, name: str) -> Path:
    path = checked_path(root, name)
    if not path.is_file():
        raise ValueError(f"Missing runtime file: {name}")
    return path


def tracked_paths(root: Path):
    """Cross-check the index in a checkout. Exported source archives have no Git metadata."""
    if not (root / ".git").exists():
        return None
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--",
         "markush", "scripts", "tests", "frontend", "docs", "integrations", "*.md", "*.txt",
         ".githooks", ".github/workflows/verify.yml", ".github/pull_request_template.md"],
        check=True, stdout=subprocess.PIPE,
    )
    return set(result.stdout.decode("utf-8").rstrip("\0").split("\0"))


def package_sources(root: Path, resources, tracked):
    """Only ship Python modules and explicitly approved data files in markush/."""
    paths = {name: source_file(root, name) for name in resources}
    pending = ["markush"]
    while pending:
        folder = pending.pop()
        for entry in sorted(checked_path(root, folder).iterdir()):
            name = entry.relative_to(root).as_posix()
            checked_path(root, name)
            if entry.is_dir():
                if entry.name == "__pycache__":
                    continue
                if not entry.name.isidentifier():
                    raise ValueError(f"Unexpected package directory: {name}")
                pending.append(name)
            elif entry.suffix == ".py":
                if not entry.stem.isidentifier() or not entry.is_file():
                    raise ValueError(f"Invalid module: {name}")
                paths[name] = entry
            elif name not in paths:
                raise ValueError(f"Unregistered runtime resource: {name}")
    if tracked is not None:
        expected = {name for name in tracked if name.startswith("markush/")}
        if expected - paths.keys():
            raise ValueError("Missing tracked runtime files: " + ", ".join(sorted(expected - paths.keys())))
        if paths.keys() - expected:
            raise ValueError("Untracked runtime files: " + ", ".join(sorted(paths.keys() - expected)))
    return paths


def offline_sources(root: Path):
    """Include versioned development sources, never directory-wide copies of local notes."""
    tracked = tracked_paths(root)
    if tracked is None:
        raise ValueError("Offline development sources require a Git checkout with a tracked file inventory.")
    template = "frontend/src/molecules-template.xlsx"
    names = {template}
    for name in tracked:
        if (name in {
                "AGENTS.md", ".github/workflows/verify.yml", "scripts/legacy_modules.json",
                ".github/pull_request_template.md", ".githooks/commit-msg", ".githooks/pre-commit",
                ".githooks/pre-push", ".githooks/reference-transaction", "frontend/quality/package-lock.json",
                "frontend/quality/package.json", "frontend/quality/eslint.config.mjs", "frontend/quality/tsconfig.json",
            }
                or (name.startswith("scripts/") and name.endswith((".py", ".ps1")))
                or (name.startswith("tests/") and name.endswith(".py"))
                or (name.startswith("tests/fixtures/stage1/") and name.endswith((".csv", "/README.md")))
                or (name.startswith(("frontend/src/", "frontend/tests/", "frontend/unit/"))
                    and name.endswith((".js", ".jsx", ".mjs", ".css", ".d.ts")))
                or name in {"frontend/index.html", "frontend/package.json", "frontend/package-lock.json",
                            "frontend/prepare-ketcher.mjs", "frontend/playwright.config.js", "frontend/vite.config.js"}):
            names.add(name)
    return {name: source_file(root, name) for name in sorted(names)}
