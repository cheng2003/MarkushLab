import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from PIL import Image

from .pdf_quality import looks_like_noisy_ocr, looks_like_wrong_language_ocr, usable_body


def pdf_command():
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().parents[2] / "scripts" / "pdf_ocr.ps1"
    return [str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script)]


def render_pages(path, pages, *, long_edge=2000):
    if os.name != "nt" or not pages:
        return {}
    try:
        request = {"path": str(path), "pages": pages, "render": True, "long_edge": long_edge}
        response = subprocess.run(
            pdf_command(), input=json.dumps(request) + "\n",
            capture_output=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW, timeout=25, check=True,
        )
        entries = [json.loads(line) for line in response.stdout.splitlines()]
        return {item["page"]: item["png"] for item in entries if item.get("png", "").startswith("iVBOR")
                and len(item["png"]) < (5_000_000 if long_edge <= 2000 else 12_000_000)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def tesseract_program():
    configured = os.environ.get("MARKUSH_TESSERACT", "").strip()
    if configured:
        return shutil.which(configured)
    portable = Path(__file__).resolve().parents[2] / "dist" / "ocr-runtime" / "tesseract.exe"
    if os.name == "nt" and portable.is_file():
        return str(portable)
    installed = shutil.which("tesseract")
    program_files = os.environ.get("ProgramFiles")
    if not installed and program_files:
        candidate = Path(program_files) / "Tesseract-OCR" / "tesseract.exe"
        if candidate.is_file():
            installed = str(candidate)
    return installed


def tesseract_data_args(program):
    data = Path(program).with_name("tessdata")
    return ["--tessdata-dir", str(data)] if data.is_dir() else []


def tesseract_languages(program):
    try:
        result = subprocess.run([program, *tesseract_data_args(program), "--list-langs"], capture_output=True, encoding="utf-8",
                                errors="replace", timeout=8, check=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = {line.strip() for line in f"{result.stdout}\n{result.stderr}".splitlines() if line.strip()}
        return lines & {"eng", "chi_sim"}
    except (OSError, subprocess.SubprocessError):
        return set()


def language_hint(languages, page):
    return (languages or {}).get(str(page)) or (languages or {}).get(page)


def ocr_body(text):
    body = usable_body(text.replace("\x00", "").strip())
    if sum(character.isalpha() for character in body) < 60 or looks_like_noisy_ocr(body):
        return ""
    return body


def readable_tsv(tsv, *, include_partial=True, column=None):
    blocks = {}
    try:
        reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            word = row["text"].strip()
            if row["level"] != "5" or not word:
                continue
            confidence = float(row["conf"])
            if not 0 <= confidence <= 100:
                continue
            count = sum(char.isalpha() for char in word)
            block = blocks.setdefault(row["block_num"], {"lines": {}, "letters": 0, "confidence": 0.0})
            block["letters"] += count
            block["confidence"] += confidence * count
            if column is not None:
                split_at, keep_right = column
                center = int(row["left"]) + int(row["width"]) / 2
                if (center >= split_at) != keep_right:
                    continue
            key = row["par_num"], row["line_num"]
            block["lines"].setdefault(key, []).append(word)
    except (KeyError, ValueError, TypeError, AttributeError, csv.Error):
        return ""
    letters = sum(block["letters"] for block in blocks.values())
    if not letters:
        return ""
    score = sum(block["confidence"] for block in blocks.values()) / letters
    if score < 75 and not include_partial:
        return ""
    selected = [
        block for block in blocks.values() if block["letters"] > 0
        and block["confidence"] / block["letters"] >= 62
    ] if score >= 75 else [
        block for block in blocks.values() if block["letters"] >= 40
        and block["confidence"] / block["letters"] >= 78
    ]
    text = "\n\n".join("\n".join(" ".join(line) for line in block["lines"].values()) for block in selected)
    return usable_body(text) if column is not None else ocr_body(text)


def column_divider(image):
    """Look for a sustained vertical gutter with body ink on both sides."""
    width = 640
    preview = image.convert("L").resize((width, max(1, round(width * image.height / image.width))))
    ink = preview.point(lambda pixel: 0 if pixel < 155 else 255).tobytes()
    columns = [ink[x::width].count(0) for x in range(width)]
    left = columns[width * 28 // 100:width * 42 // 100]
    right = columns[width * 58 // 100:width * 72 // 100]
    body_ink = min(sum(left) / len(left), sum(right) / len(right))
    if body_ink < preview.height * .008:
        return None
    gaps = []
    start = last = None
    for x in range(width * 35 // 100, width * 65 // 100):
        if columns[x] > body_ink * .34:
            continue
        # Small page-number or line-number marks may interrupt a gutter.
        if last is None or x - last > 3:
            start = x
        last = x
        gaps.append((start, last + 1))
    if not gaps:
        return None
    start, end = max(gaps, key=lambda pair: (pair[1] - pair[0], -abs(sum(pair) - width)))
    if end - start < width * .018:
        return None
    middle = (start + end) // 2
    return (round(image.width * (middle - 2) / width),
            round(image.width * (middle + min(8, (end - start) // 3)) / width))


def merged_ocr_lines(tsv, left_end, right_start):
    """Detect repeated OCR lines spanning a detected blank gutter."""
    sides = {}
    try:
        for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row["level"] != "5" or sum(char.isalpha() for char in row["text"]) < 3:
                continue
            left = int(row["left"])
            side = 1 if left + int(row["width"]) < left_end else 2 if left > right_start else 0
            key = row["block_num"], row["par_num"], row["line_num"]
            sides[key] = sides.get(key, 0) | side
    except (KeyError, ValueError, TypeError, csv.Error):
        return False
    return sum(side == 3 for side in sides.values()) >= 3


def tesseract_tsv(program, png, language, layout):
    reply = subprocess.run([program, "stdin", "stdout", *tesseract_data_args(program),
                            "-l", language, "--psm", str(layout), "tsv"],
                           input=png, capture_output=True, timeout=45, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return reply.stdout.decode("utf-8")


def tesseract_page(program, png, language):
    full_page = tesseract_tsv(program, png, language, 3)
    body = readable_tsv(full_page, include_partial=False)
    try:
        with Image.open(io.BytesIO(png)) as image:
            if divider := column_divider(image):
                left_end, right_start = divider
                if not body or merged_ocr_lines(full_page, left_end, right_start):
                    columns = []
                    for bounds in ((0, 0, left_end, image.height),
                                   (right_start, 0, image.width, image.height)):
                        with io.BytesIO() as stream:
                            image.crop(bounds).save(stream, "PNG")
                            text = readable_tsv(tesseract_tsv(program, stream.getvalue(), language, 6))
                        columns.append(text)
                    # A failed crop must not discard a column the full-page pass accepted.
                    if body and not all(columns):
                        split_at = (left_end + right_start) / 2
                        columns = [text or readable_tsv(full_page, include_partial=False, column=(split_at, index == 1))
                                   for index, text in enumerate(columns)]
                    if any(columns):
                        return "\n\n".join(filter(None, columns))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return body or readable_tsv(full_page)


def recognize_tesseract(path, pages, progress, stop, languages):
    program = tesseract_program()
    available = tesseract_languages(program) if program else set()
    plan = {}
    for page in pages:
        hint = (language_hint(languages, page) or "").split("-", 1)[0]
        if hint == "en" and "eng" in available:
            plan[page] = "eng"
        elif hint == "zh" and "chi_sim" in available:
            plan[page] = "chi_sim+eng" if "eng" in available else "chi_sim"
        elif not hint and available:
            plan[page] = "chi_sim+eng" if available == {"eng", "chi_sim"} else next(iter(sorted(available)))
    recognized = {}
    selected = list(plan)
    workers = min(4, max(1, os.cpu_count() or 2))

    def process_one(page, encoded):
        if stop.is_set():
            return page, ""
        try:
            png = base64.b64decode(encoded, validate=True)
            body = tesseract_page(program, png, plan[page])
            lang_tag = "en" if plan[page] == "eng" else None
            if body and not looks_like_wrong_language_ocr(body, lang_tag):
                return page, body
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return page, ""

    for start in range(0, len(selected), workers):
        if stop.is_set():
            raise InterruptedError
        batch = selected[start:start + workers]
        pictures = render_pages(path, batch, long_edge=3000)
        targets = [(page, pictures[page]) for page in batch if page in pictures]
        if len(targets) > 1:
            with ThreadPoolExecutor(max_workers=len(targets)) as pool:
                results = list(pool.map(lambda item: process_one(*item), targets))
        else:
            results = [process_one(*item) for item in targets]
        if stop.is_set():
            raise InterruptedError
        for page, body in results:
            if body:
                recognized[page] = body
        progress(f"Tesseract OCR {start + len(batch)}/{len(selected)} 页")
    return recognized, set(plan)


def recognize_pages(path, pages, progress, stop, *, languages=None):
    page_languages = dict(languages) if languages else {}
    try:
        recognized, failed = recognize_windows_pages(path, pages, progress, stop, languages=page_languages)
        windows_error = None
    except ValueError as error:
        recognized, failed, windows_error = {}, list(pages), error
    pending = [page for page in pages if page not in recognized]
    if not pending:
        return recognized, failed
    recovered, tried = recognize_tesseract(path, pending, progress, stop, page_languages)
    if windows_error and not tried:
        raise windows_error
    recognized.update(recovered)
    return recognized, sorted((set(failed) | tried) - recognized.keys())


def recognize_windows_pages(path, pages, progress, stop, *, languages=None):
    if os.name != "nt":
        raise ValueError("本机 OCR 需要 Windows 和已安装的 OCR 语言包。")
    pending = set(pages)
    recognized = {}
    failed = []
    output = Queue()
    wrong_lang_streak = 0
    inferred_en = False

    def read_output(stream):
        try:
            for line in stream:
                output.put(line)
        except (UnicodeError, OSError):
            pass
        finally:
            output.put(None)

    with subprocess.Popen(
        pdf_command(),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        reader = Thread(target=read_output, args=(process.stdout,), daemon=True)
        reader.start()
        try:
            process.stdin.write(json.dumps({"path": str(path), "pages": pages, "languages": languages or {}}) + "\n")
            process.stdin.close()
            deadline = monotonic() + 45
            while True:
                if stop.is_set():
                    raise InterruptedError
                try:
                    line = output.get(timeout=0.5)
                except Empty:
                    if monotonic() >= deadline:
                        raise ValueError("本机 OCR 超时。可重试或按原件页补录。")
                    continue
                if line is None:
                    break
                entry = json.loads(line)
                page = entry["page"]
                pending.remove(page)
                if entry["failed"]:
                    failed.append(page)
                else:
                    text = ocr_body(entry["text"])
                    expected = language_hint(languages, page)
                    actual = entry.get("language", "").split("-", 1)[0]
                    if expected and actual != expected.split("-", 1)[0]:
                        failed.append(page)
                        text = ""
                    elif text and looks_like_wrong_language_ocr(text, entry.get("language")):
                        failed.append(page)
                        text = ""
                        if actual == "zh" and isinstance(languages, dict):
                            languages.setdefault(str(page), "en-US")
                            wrong_lang_streak += 1
                            if wrong_lang_streak >= 2 and not recognized and len(pending) >= 2:
                                inferred_en = True
                                for remaining in list(pending):
                                    languages.setdefault(str(remaining), "en-US")
                                    failed.append(remaining)
                                pending.clear()
                                process.kill()
                                break
                    elif text:
                        wrong_lang_streak = 0
                    if text:
                        recognized[page] = text
                done = len(pages) - len(pending)
                if done % 10 == 0 or not pending:
                    progress(f"本地 OCR {done}/{len(pages)} 页")
                deadline = monotonic() + 45
            if not inferred_en:
                code = process.wait(timeout=5)
                if code == 3:
                    raise ValueError("本机缺少可用的 Windows OCR 语言包。可补录原件证据或安装语言包后重试。")
                if code != 0 or pending:
                    raise ValueError("本机 OCR 未完成。可重试或按原件页补录。")
        except InterruptedError:
            raise
        except (OSError, KeyError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
            raise ValueError("本机 OCR 未完成。可重试或按原件页补录。") from exc
        finally:
            if process.poll() is None:
                process.kill()
            reader.join(timeout=5)
    return recognized, failed
