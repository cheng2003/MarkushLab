"""Run one artificial workload per fresh Python process, using only disposable projects."""
import ctypes
import json
import os
from itertools import combinations
from pathlib import Path
import sys
import tempfile
import threading
import time

import pytest

os.environ["MARKUSH_LOCAL_ONLY"] = "1"
sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parents[1] / "tests")]
from tests.support.workspace_v2 import lab, post, upload
from tests.support.review_examples import batch_request, series, table


def memory_mib():
    if os.name != "nt":
        with open("/proc/self/statm", encoding="ascii") as stream:
            return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32),
                    ("peak", ctypes.c_size_t), ("working", ctypes.c_size_t),
                    ("other", ctypes.c_size_t * 6)]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.working / 2**20


def verify_assignments(values, trial, body, view):
    """Resolve the chosen preview keys and compare ownership after a real save and reload."""
    from markush.chemistry import import_csv
    from markush.assignment_trace import input_assignment_trace
    records = import_csv(table(values).encode(), retain_unspecified=True)
    options = {(f["key"], o["key"]): o["assignments"] for f in trial["families"] for o in f["options"]}
    chosen = {key: options[s["family"], s["option"]][key] for s in body["selections"] for key in s["ids"]}
    group = dict(name="fixture", core=trial["core"], assignments={**trial["auto"], **chosen})
    reopened = {r["id"]: r for r in view["rows"]}
    for row in records:
        original = input_assignment_trace(row, dict(groups=[group]))
        assert original["status"] == "rebuilt"
        cells = reopened[row["id"]]["cells"]
        for item in original["assignments"][0]["terms"]:
            slot, = item["slots"]
            entry, = cells["0/" + slot]
            assert entry["alignment"] == item["alignment"] == "unique"
            assert set(entry["atoms"]) == set(item["atom_indices"]), (row["id"], slot)
            assert set(entry["attachments"]) == set(item["attachment_atoms"]), (row["id"], slot)
    return len(records)


def run(client, root, name):
    core, values = series(name)
    times = {}
    samples = [memory_mib()]
    done = threading.Event()

    def monitor():
        while not done.wait(.02):
            samples.append(memory_mib())

    def measure(key, action):
        start = time.perf_counter()
        value = action()
        times[key] = round(time.perf_counter() - start, 4)
        return value

    def match():
        task = post(client, url, json=dict(core=core, expected_head=None))
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            job = client.get(root + "/jobs/" + task["job_id"]).json()
            if job["status"] == "done":
                return task["job_id"], job["result"]
            assert job["status"] != "failed", job["error"]
            time.sleep(.05)
        raise TimeoutError(name)

    thread = threading.Thread(target=monitor)
    thread.start()
    try:
        csv = table(values)
        batch = measure("import", lambda: upload(client, root, csv).json()["batch_id"])
        url = root + "/batches/" + batch + "/drawing"
        job_id, trial = measure("match", match)
        body = dict(job_id=job_id, expected_head=None, **batch_request(trial))
        selected = sum(len(s["ids"]) for s in body["selections"])
        assert selected + len(trial["auto"]) == len(values)
        preview = measure("verify", lambda: post(client, url + "/preview", json=body))
        assert not preview["strict"]["lost"]
        saved = measure("save", lambda: post(client, url + "/apply", json=dict(
            expected_head=None, preview_id=preview["preview_id"], confirmed=True)))
        base = root + "/revisions/" + saved["revision_id"] + "/workspace"
        view = measure("reopen", lambda: client.get(base + "/variables").json())
        assert len(view["rows"]) == len(values) and all(row["rebuilt"] for row in view["rows"])
        slot = "R17" if name == "complex" else "R1"
        col = next(c for c in view["variables"] if c["slot"] == slot)
        target = dict(line=2, slot=slot, group=col["group"])
        catalog = measure("cuts", lambda: post(client, base + "/cuts", json=target))
        for bonds in combinations([x["bond"] for x in catalog["choices"]], catalog["minimum"]):
            req = dict(target, scope="one", basis=catalog["basis"], bond=bonds[0], additional=list(bonds[1:]))
            response = measure("cut_preview", lambda: client.post(base + "/cuts/preview", json=req))
            if response.is_success and response.json()["changes"]:
                assert not response.json()["strict"]["lost"]
                break
        else:
            raise AssertionError("No alternate verified cut: " + response.text[:180])
        export = measure("word", lambda: client.post(base + "/variables/word", json=dict(
            digest=view["digest"], variables=[c["key"] for c in view["variables"]], actual=True, editable=True)))
        assert export.is_success and export.content[:2] == b"PK", export.text[:150]
        peak = max(*samples, memory_mib())
        done.set()
        verified = verify_assignments(values, trial, body, view)
        return dict(case=name, rows=len(values), selected=selected, families=len(trial["families"]),
                    checked_ownership=verified, seconds=times, peak_mib=round(peak, 1), word_bytes=len(export.content))
    finally:
        done.set()
        thread.join()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        fixture = lab.__wrapped__(Path(folder), patch)
        client, root, _ = next(fixture)
        try:
            for mode in ("cold", "warm"):
                if mode == "warm":
                    root = "/api/projects/" + post(client, "/api/projects", json={"name": "Repeat"})["id"]
                print(json.dumps(dict(mode=mode, **run(client, root, sys.argv[1]))), flush=True)
        finally:
            fixture.close()
