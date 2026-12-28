"""Compare full frontend diagnostics with an explicit Git baseline."""
import argparse
import collections
import difflib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

FRONT = Path(__file__).resolve().parents[1]
ROOT = FRONT.parent
TOOLS = FRONT / "quality/node_modules"
SOURCE = re.compile(r"^(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)$", re.M)
TOKEN = re.compile(r"\w+|[^\w\s]")


def tokens(text):
    result = []
    end = 0
    line = 1
    for match in TOKEN.finditer(text):
        whitespace = text[end:match.start()]
        line += whitespace.count("\n")
        result.append((match.group(), whitespace, line))
        end = match.end()
    result.append(("<EOF>", text[end:], line + text[end:].count("\n")))
    return result


def token_map(left, right):
    matcher = difflib.SequenceMatcher(None, [t[0] for t in left], [t[0] for t in right])
    return {block.b + i: block.a + i for block in matcher.get_matching_blocks()
            for i in range(block.size)}


def source_token_map(old_lines, new_lines, left, right):
    """Anchor unchanged source lines before matching tokens in edited regions."""
    old_by_line = collections.defaultdict(list)
    new_by_line = collections.defaultdict(list)
    for index, token in enumerate(left):
        old_by_line[token[2]].append(index)
    for index, token in enumerate(right):
        new_by_line[token[2]].append(index)
    result = {}
    old_end = new_end = 0
    blocks = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_matching_blocks()
    for block in blocks:
        old_start = next((old_by_line[n][0] for n in range(block.a + 1, len(old_lines) + 2)
                          if old_by_line[n]), len(left))
        new_start = next((new_by_line[n][0] for n in range(block.b + 1, len(new_lines) + 2)
                          if new_by_line[n]), len(right))
        for new_index, old_index in token_map(left[old_end:old_start], right[new_end:new_start]).items():
            result[new_end + new_index] = old_end + old_index
        for offset in range(block.size):
            old_indices = old_by_line[block.a + offset + 1]
            new_indices = new_by_line[block.b + offset + 1]
            for old_index, new_index in zip(old_indices, new_indices):
                if left[old_index][0] == right[new_index][0]:
                    result[new_index] = old_index
        if block.size:
            old_end = next((old_by_line[n][0] for n in range(block.a + block.size + 1, len(old_lines) + 2)
                            if old_by_line[n]), len(left))
            new_end = next((new_by_line[n][0] for n in range(block.b + block.size + 1, len(new_lines) + 2)
                            if new_by_line[n]), len(right))
    if left and right and left[-1][0] == right[-1][0] == "<EOF>":
        result[len(right) - 1] = len(left) - 1
    return result


def format_diagnostics(source, formatted):
    original, output = tokens(source), tokens(formatted)
    mapping = token_map(original, output)
    inverse = {old: new for new, old in mapping.items()}
    issues = {}
    for i, (text, whitespace, _) in enumerate(original):
        j = inverse.get(i)
        if j is None:
            issues[i] = (text, whitespace, "<removed>")
        elif whitespace != output[j][1]:
            issues[i] = (text, whitespace, output[j][1])
    for j, (text, whitespace, _) in enumerate(output):
        if j in mapping:
            continue
        next_original = next((mapping[k] for k in range(j + 1, len(output)) if k in mapping), len(original)-1)
        issues[next_original] = (*issues.get(next_original, ()), "<inserted>", text, whitespace)
    return original, issues


def run(args, cwd, allowed=(0,)):
    p = subprocess.run(args, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace")
    if p.returncode not in allowed:
        raise RuntimeError(f"{args[0]} exited {p.returncode}: {p.stderr[:3000]}")
    return p.stdout


def link_directory(target, link):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                       stdout=subprocess.DEVNULL)


def collect(front):
    eslint = json.loads(run(["node", str(TOOLS / "eslint/bin/eslint.js"), "--config",
                            str(FRONT / "quality/eslint.config.mjs"), "src/**/*.{js,jsx}",
                            "--format", "json"], front, (0, 1)))
    types = run(["node", str(TOOLS / "typescript/bin/tsc"), "-p", "quality/tsconfig.all.json",
                 "--pretty", "false"], front, (0, 2))
    if types.count("error TS") != len(SOURCE.findall(types)):
        raise RuntimeError("Unparsed TypeScript diagnostics; inspect tsc output directly")
    formatted = json.loads(run(["node", str(FRONT / "quality/format-all.mjs"), str(front)], front))
    files = {name: (front / name).read_text(encoding="utf-8-sig").splitlines(keepends=True)
             for name in formatted}
    diagnostics = collections.defaultdict(list)
    for file in eslint:
        name = Path(file["filePath"]).relative_to(front).as_posix()
        for msg in file["messages"]:
            diagnostics[name].append((msg.get("line", 1), msg.get("column", 1),
                                      ("eslint", msg.get("ruleId"), msg["severity"], msg["message"])))
    for name, line, col, code, message in SOURCE.findall(types):
        name = name.replace("\\", "/")
        # Keep dependency diagnostics too, with paths normalized across the two roots.
        for base in (str(front).replace("\\", "/"), str(FRONT).replace("\\", "/")):
            message = message.replace(base, "<frontend>")
            if name.startswith(base + "/"):
                name = name[len(base) + 1:]
        if "node_modules/" in name:
            name = "node_modules/" + name.split("node_modules/", 1)[1]
        message = message.replace("\\", "/")
        message = re.sub(r"""(?:[A-Za-z]:)?[^\s'"]*?/node_modules/""", "<node_modules>/", message)
        diagnostics[name].append((int(line), int(col), ("ts", code, message)))
    formatting = {name: format_diagnostics((front / name).read_text(encoding="utf-8-sig"), formatted[name])
                  for name in files}
    return files, diagnostics, formatting


def compare(before, after):
    old_files, old_diag, old_fmt = before
    files, diag, fmt = after
    failures = []
    for name in sorted(set(diag) | set(fmt)):
        old = old_files.get(name, [])
        new = files.get(name, [])
        mapping = {}
        for block in difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks():
            for offset in range(block.size):
                mapping[block.b + offset] = block.a + offset
        previous = collections.Counter(old_diag.get(name, []))
        for line, col, message in diag.get(name, []):
            if name not in files and name not in old_files:
                old_line = line
            else:
                old_line = mapping.get(line - 1, -1) + 1
            key = (old_line, col, message)
            if previous[key]:
                previous[key] -= 1
            else:
                failures.append(f"{name}:{line}:{col} {message}")
        if name in fmt:
            # Formatting is independent of other source files. Both runs use the
            # same formatter and configuration, so identical source has no delta.
            if name in old_files and old == new:
                continue
            if new and not new[-1].endswith("\n") and (not old or old[-1].endswith("\n")):
                failures.append(f"{name}:{len(new)} missing final newline")
            for i, line in enumerate(new):
                if i not in mapping and line.rstrip("\r\n").endswith((" ", "\t")):
                    failures.append(f"{name}:{i+1} trailing whitespace")
            new_tokens, new_issues = fmt[name]
            old_tokens, old_issues = old_fmt.get(name, ([], {}))
            matched = source_token_map(old, new, old_tokens, new_tokens)
            for index, issue in new_issues.items():
                # Formatting is checked on edited source lines. Prettier may
                # change its token alignment elsewhere after an unrelated
                # edit, especially around JSX and arrow functions.
                if new_tokens[index][2] - 1 in mapping:
                    continue
                previous = old_issues.get(matched.get(index))
                if previous != issue:
                    failures.append(f"{name}:{new_tokens[index][2]} prettier formatting change")
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, help="Git commit or branch to compare against")
    args = parser.parse_args()
    repository = Path(os.environ.get("MARKUSH_QUALITY_REPOSITORY", ROOT))
    commit = run(["git", "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}"], repository).strip()
    archive = subprocess.run(["git", "archive", commit, "frontend/src"], cwd=repository,
                             capture_output=True, check=True).stdout
    with tempfile.TemporaryDirectory(prefix="markush-quality-") as tmp:
        base = Path(tmp) / "frontend"
        base.mkdir()
        # The archive is generated from the selected local Git commit.
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for member in tar:
                if not member.isfile():
                    continue
                relative = Path(member.name).relative_to("frontend")
                if ".." in relative.parts:
                    raise ValueError("Invalid archive path")
                dest = base / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(tar.extractfile(member).read())
        (base / "quality").mkdir()
        for name in ("tsconfig.json", "tsconfig.all.json"):
            shutil.copy2(FRONT / "quality" / name, base / "quality" / name)
        for name in ("package.json", ".prettierrc.json"):
            shutil.copy2(FRONT / name, base / name)
        link_directory(FRONT / "node_modules", base / "node_modules")
        try:
            before = collect(base)
            after = collect(FRONT)
            failures = compare(before, after)
        finally:
            # Remove the junction itself before TemporaryDirectory cleanup.
            link = base / "node_modules"
            if link.is_symlink():
                link.unlink()
            elif link.exists():
                os.rmdir(link)
    print(f"Baseline {commit}; new diagnostics: {len(failures)}")
    for failure in failures[:200]:
        print(failure)
    if len(failures) > 200:
        print(f"... {len(failures) - 200} more")
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
