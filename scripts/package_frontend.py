"""Check Vite's dependency graph and the build's module-to-chunk inventory."""
import hashlib
import json
from pathlib import Path
import re

if __package__:
    from .package_sources import checked_path, source_file
else:
    from package_sources import checked_path, source_file


# Allow an incremental migration, one entry point at a time. Never infer
# ownership from the output filename (Rollup may merge or rename chunks).
ENTRY_SOURCES = {
    "workspace": ("src/workspace/DesignWorkspace.jsx", "src/app/DesignWorkspace.jsx"),
    "tools": ("src/workspace/ProjectTools.jsx", "src/features/projects/ProjectTools.jsx"),
    "editor": ("src/Editor.jsx", "src/features/structure-editor/StructureEditor.jsx"),
    "selection": ("src/CanvasSelection.jsx", "src/features/structure-editor/CanvasSelection.jsx"),
}
TEMPLATE = "src/molecules-template.xlsx"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reachable(graph, dynamic=True):
    todo, visited = ["index.html"], set()
    while todo:
        key = todo.pop()
        if key in visited:
            continue
        if key not in graph:
            raise ValueError(f"Missing Vite dependency: {key}")
        visited.add(key)
        todo.extend(graph[key].get("imports", ()))
        if dynamic:
            todo.extend(graph[key].get("dynamicImports", ()))
    return [graph[key] for key in visited]


def ketcher_resources(root, modules, live, files):
    """Check public dependencies independently of the generated Vite file inventory."""
    prefix = "node_modules/ketcher-standalone/dist/main.js"
    if modules.get(prefix) not in live:
        # External Indigo deployments must include the actual WebAssembly runtime.
        if "ketcher/indigo.wasm" not in files:
            raise ValueError("Missing standalone Ketcher module or external Indigo runtime")
    else:
        source_file(root, "frontend/" + prefix)
    expected = {}
    for package in ("ketcher-react", "ketcher-standalone"):
        base = "frontend/node_modules/" + package + "/dist"
        dist = checked_path(root, base)
        if not dist.is_dir() and modules.get(prefix) not in live:
            continue
        if not dist.is_dir():
            raise ValueError("Missing Ketcher dependencies")
        todo = [dist]
        while todo:
            for item in todo.pop().iterdir():
                rel = item.relative_to(dist).as_posix()
                if not (rel.split("/")[0] in {"assets", "fonts", "static", "indigo"}
                        or re.fullmatch(r"[^/]+\.(wasm|woff2?|ttf|json|svg|png|data)", rel, re.I)):
                    continue
                path = checked_path(dist, rel)
                if path.is_dir():
                    todo.append(path)
                else:
                    expected["ketcher/" + rel] = digest(source_file(dist, rel))
    actual = {key: value for key, value in files.items() if key.startswith("ketcher/")}
    if modules.get(prefix) not in live and not expected:
        expected["ketcher/indigo.wasm"] = files["ketcher/indigo.wasm"]
    if expected != actual:
        raise ValueError("Missing or changed public Ketcher assets")
    return expected


def frontend_files(root: Path, output: Path):
    if output.is_symlink() or (hasattr(output, "is_junction") and output.is_junction()):
        raise ValueError("Unexpected link to frontend output")
    manifest = json.loads(source_file(output, ".vite/manifest.json").read_text(encoding="utf-8"))
    inventory = json.loads(source_file(output, ".vite/markush.json").read_text(encoding="utf-8"))
    modules, sources, files = (inventory[k] for k in ("modules", "sources", "files"))
    for name, expected in sources.items():
        if name not in {"index.html", "package-lock.json", "vite.config.js", "prepare-ketcher.mjs"} and not (
                name.startswith("src/") and name.endswith((".js", ".jsx", ".css", ".xlsx"))):
            raise ValueError(f"Unexpected Vite source: {name}")
        if digest(source_file(root, "frontend/" + name)) != expected:
            raise ValueError(f"Stale frontend build: {name}")

    chunks = reachable(manifest)
    initial = {chunk["file"] for chunk in reachable(manifest, dynamic=False)}
    live = {chunk["file"] for chunk in chunks}
    lazy = {chunk["file"] for chunk in chunks if chunk.get("isDynamicEntry")}
    required = {"index.html", *live}
    for chunk in chunks:
        required.update(chunk.get("css", ()))
        required.update(chunk.get("assets", ()))
    for role, alternatives in ENTRY_SOURCES.items():
        candidates = [name for name in alternatives if name in modules and name in sources]
        if len(candidates) != 1 or modules[candidates[0]] not in live:
            raise ValueError(f"Missing or ambiguous frontend entry: {role}")
        target = modules[candidates[0]]
        if role != "selection" and (target in initial or target not in lazy):
            raise ValueError(f"Missing lazy frontend entry: {role}")
    if not any(chunk.get("src", "").startswith("node_modules/ketcher-react/") for chunk in chunks):
        raise ValueError("Missing Ketcher frontend dependency")
    template = manifest.get(TEMPLATE, {}).get("file")
    if template not in required or files.get(template) != digest(source_file(root, "frontend/" + TEMPLATE)):
        raise ValueError("Missing or outdated Excel template")
    if not any(name.endswith(".css") for name in required):
        raise ValueError("Missing frontend CSS")
    assets = re.findall(r'(?:src|href)="/(assets/[^"]+)"', source_file(output, "index.html").read_text(encoding="utf-8"))
    if manifest["index.html"]["file"] not in assets or not set(assets) <= required:
        raise ValueError("Missing frontend entry assets")
    required.update(ketcher_resources(root, modules, live, files))
    if required != files.keys():
        raise ValueError(f"Missing or unused build assets: {sorted(required ^ files.keys())}")
    paths = {}
    for name in sorted(required):
        if name != "index.html" and not (
                name.startswith(("assets/", "ketcher/")) and
                name.lower().endswith((".js", ".css", ".wasm", ".woff", ".woff2", ".ttf", ".json", ".svg",
                                       ".png", ".data", ".xlsx"))):
            raise ValueError(f"Unexpected frontend asset: {name}")
        file = source_file(output, name)
        if digest(file) != files[name]:
            raise ValueError(f"Damaged frontend asset: {name}")
        paths["frontend/dist/" + name] = file
    return paths
