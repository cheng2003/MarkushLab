"""Audit Python aliases. Only static or literal legacy imports in markush are forbidden."""

import argparse
import ast
from collections.abc import Collection, Iterator
from importlib import import_module
from importlib.util import resolve_name
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
FORWARDER = (
    '"""Compatibility alias for {package}.{module}."""\n'
    "import sys\n"
    "from {package} import {module} as _implementation\n"
    "sys.modules[__name__] = _implementation\n"
)


def alias_targets(root: Path = ROOT) -> dict[str, str]:
    """Check historical coverage and derive each target from the forwarding import."""
    paths = {
        f"markush.{p.stem}": p
        for p in sorted((root / "markush/_compat").glob("*.py"))
        if p.stem != "__init__"
    }
    history = json.loads((root / "scripts/legacy_modules.json").read_text("utf8"))
    missing = {f"markush.{Path(name).stem}" for name in history} - paths.keys()
    if missing:
        raise ValueError(f"Missing legacy aliases: {sorted(missing)}")
    targets = {}
    for name, path in paths.items():
        tree = ast.parse(path.read_text("utf8"), filename=str(path))
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)]
        if (
            len(imports) != 1
            or imports[0].level
            or len(imports[0].names) != 1
            or imports[0].names[0].name == "*"
        ):
            raise ValueError(f"Expected one direct forwarding import in {path}")
        package, module = imports[0].module, imports[0].names[0].name
        target = f"{package}.{module}"
        # Check the entire syntax tree before execution, allowing changes in formatting.
        expected = ast.parse(FORWARDER.format(package=package, module=module))
        if (
            not target.startswith("markush.")
            or target.startswith("markush._compat.")
            or target in paths
            or not root.joinpath(*target.split(".")).with_suffix(".py").is_file()
            or ast.dump(tree) != ast.dump(expected)
        ):
            raise ValueError(f"Invalid alias {name} -> {target}")
        targets[name] = target
    return targets


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _import_name(call: ast.Call, package: str) -> str | None:
    keywords = {item.arg: item.value for item in call.keywords}
    name = _literal(call.args[0] if call.args else keywords.get("name"))
    if name and name.startswith("."):
        base = call.args[1] if len(call.args) > 1 else keywords.get("package")
        if not (isinstance(base, ast.Name) and base.id == "__package__"):
            package = _literal(base)
        return resolve_name(name, package) if package else None
    return name


def _builtin_names(call: ast.Call, package: str) -> set[str | None]:
    """Resolve __import__ and its fromlist. None marks a part that needs manual review."""
    args = dict(zip(("name", "globals", "locals", "fromlist", "level"), call.args))
    args.update((item.arg, item.value) for item in call.keywords)
    if None in args or any(isinstance(arg, ast.Starred) for arg in call.args):
        return {None}
    name = _literal(args.get("name"))
    level = args.get("level", ast.Constant(0))
    if name is None or not isinstance(level, ast.Constant) or not isinstance(level.value, int):
        return {None}
    if level.value:
        context = args.get("globals")
        if not (
            0 < level.value <= len(package.split(".")) and context and ast.unparse(context) == "globals()"
        ):
            return {None}
        name = resolve_name("." * level.value + name, package)
    names = {name}
    items = args.get("fromlist")
    if isinstance(items, (ast.List, ast.Tuple)):
        for item in items.elts:
            suffix = _literal(item)
            names.add(f"{name}.{suffix}" if suffix and suffix != "*" else None)
    elif items is not None and not (isinstance(items, ast.Constant) and items.value is None):
        names.add(None)
    return names


def references(source: str, package: str, aliases: Collection[str]) -> Iterator[tuple[int, str, str]]:
    """Yield (line, kind, old module). Import aliases and patch bindings are file-local estimates."""
    tree = ast.parse(source)
    bindings = {}
    assignments = {}

    def legacy(name):
        name = name.replace("markush._compat.", "markush.", 1)
        module = ".".join(name.split(".")[:2])
        return module if module in aliases else None

    def qualified(node):
        if isinstance(node, ast.Name):
            return bindings.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return f"{qualified(node.value)}.{node.attr}"
        return ""

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            prefix = ""
            if isinstance(node, ast.ImportFrom):
                prefix = resolve_name("." * node.level + (node.module or ""), package) + "."
            used = set()
            for item in node.names:
                name = prefix + item.name
                if item.asname or prefix:
                    bindings[item.asname or item.name] = name
                if old := legacy(name):
                    used.add(old)
            for old in sorted(used):
                yield node.lineno, "import", old
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "__module__" and (old := legacy(_literal(node.value) or "")):
                    yield node.lineno, "metadata", old
                elif isinstance(node.value, ast.Call):
                    assignments[node.value] = target.id

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, (ast.Name, ast.Attribute)):
            continue
        func = qualified(node.func)
        if func in ("importlib.import_module", "__import__", "builtins.__import__"):
            library = func == "importlib.import_module"
            names = {_import_name(node, package)} if library else _builtin_names(node, package)
            if None in names:
                yield node.lineno, "dynamic", "?"
            for old in sorted({alias for name in names if name and (alias := legacy(name))}):
                if library and node in assignments:
                    bindings[assignments[node]] = old
                yield node.lineno, "import", old
        elif node.args and func.endswith((".setattr", ".delattr", ".patch", ".patch.object")):
            if old := legacy(_literal(node.args[0]) or qualified(node.args[0])):
                yield node.lineno, "patch", old


def consumers(root: Path, aliases: Collection[str], folders=("markush", "tests", "scripts")) -> dict:
    report = {folder: {} for folder in folders}
    for folder in folders:
        for path in sorted((root / folder).rglob("*.py")):
            relative = path.relative_to(root)
            if relative.parent == Path("markush/_compat") and f"markush.{path.stem}" in aliases:
                continue
            package = ".".join(relative.parent.parts)
            for line, kind, old in references(path.read_text("utf8"), package, aliases):
                locations = report[folder].setdefault(kind, {}).setdefault(old, [])
                locations.append(f"{relative.as_posix()}:{line}")
    return report


def _probe(order: str, names: list[str]) -> list[str]:
    """The child imports only names resolved against this checkout's alias files."""
    targets = alias_targets()
    checked = []
    for old in names:
        new = targets[old]
        if order == "legacy_first" and new in sys.modules:
            continue  # A previous target loaded this dependency. Retry it in a fresh interpreter.
        if old in sys.modules:
            raise RuntimeError(f"Unexpected early legacy import: {old}")
        first, second = (old, new) if order == "legacy_first" else (new, old)
        module = import_module(first)
        if (
            module is not import_module(second)
            or module is not getattr(sys.modules["markush"], old.split(".")[1])
            or module.__name__ != new
            or Path(module.__file__).resolve() != ROOT.joinpath(*new.split(".")).with_suffix(".py")
        ):
            raise RuntimeError(f"Different module objects: {first}, {second}")
        checked.append(old)
    return checked


def verify_orders(targets: Collection[str]) -> dict[str, int]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("MARKUSH_", "WORKBUDDY_", "DEEPSEEK_"))
    }
    env["MARKUSH_LOCAL_ONLY"] = "1"
    counts = {}
    for order in ("legacy_first", "canonical_first"):
        pending = set(targets)
        while pending:
            result = subprocess.run(
                [sys.executable, "-B", "-m", "scripts.diagnostics.compatibility", "--probe", order],
                cwd=ROOT,
                env=env,
                input=json.dumps(sorted(pending)),
                text=True,
                stdout=subprocess.PIPE,
                check=True,
                timeout=60,
            )
            checked = set(json.loads(result.stdout))
            if not checked or not checked <= pending:
                raise RuntimeError(f"Cannot isolate {order}: {sorted(pending)}")
            pending -= checked
        counts[order] = len(targets)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static", action="store_true", help="skip runtime identity checks")
    parser.add_argument("--probe", choices=("legacy_first", "canonical_first"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        print(json.dumps(_probe(args.probe, json.load(sys.stdin))))
        return
    targets = alias_targets()
    uses = consumers(ROOT, targets)
    violations = uses["markush"].get("import")
    report = {
        "aliases": targets,
        "verified": {} if args.static or violations else verify_orders(targets),
        "consumers": uses,
        "limits": (
            "Python sources in markush, tests and scripts only. File-level name binding may miss "
            "scope changes. Computed imports, indirect patches and external clients need review."
        ),
    }
    print(json.dumps(report, indent=2))
    if violations:
        raise SystemExit("Legacy imports in markush production code")


if __name__ == "__main__":
    main()
