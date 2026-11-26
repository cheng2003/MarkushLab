import json
import os
import re
import subprocess
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic


def recognize_pages(path, pages, progress, stop):
    if os.name != "nt":
        raise ValueError("本机 OCR 需要 Windows 和已安装的 OCR 语言包。")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().parents[1] / "scripts" / "pdf_ocr.ps1"
    pending = set(pages)
    recognized = {}
    failed = []
    output = Queue()

    def read_output(stream):
        try:
            for line in stream:
                output.put(line)
        except (UnicodeError, OSError):
            pass
        finally:
            output.put(None)

    with subprocess.Popen(
        [str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        reader = Thread(target=read_output, args=(process.stdout,), daemon=True)
        reader.start()
        try:
            process.stdin.write(json.dumps({"path": str(path), "pages": pages}) + "\n")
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
                    text = entry["text"].replace("\x00", "").strip()
                    # WinRT sometimes inserts spaces between neighboring Han characters.
                    text = re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])", "", text)
                    # Keep pages with just running headers or sparse figure labels in manual review.
                    if sum(character.isalpha() for character in text) >= 60:
                        recognized[page] = text
                done = len(pages) - len(pending)
                if done % 10 == 0 or not pending:
                    progress(f"本地 OCR {done}/{len(pages)} 页")
                deadline = monotonic() + 45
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
