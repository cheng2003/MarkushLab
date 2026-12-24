"""Offline first-drawing regression. Synthetic data only, no model calls or live projects."""
from argparse import ArgumentParser
from collections import Counter
import csv
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

os.environ["MARKUSH_LOCAL_ONLY"] = "1"
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "tests")]
from fastapi.testclient import TestClient
from rdkit import Chem

from markush.app import create_app
from markush.assignment_trace import _trace_assignment
from markush.chemistry import import_csv, rebuild
from markush.stage1_drawing import history_for
from markush.storage import decode
from tests.support.review_examples import OTHERS, TAILS, series, table


def request(client, url, **body):
    result = client.post(url, json=body)
    assert result.is_success, (url.split("/")[-1], result.text[:300])
    return result.json()


def begin(client, root, path, core, head):
    job = request(client, path, expected_head=head, core=core)["job_id"]
    deadline = monotonic() + 180
    while monotonic() < deadline:
        task = client.get(root + "/jobs/" + job).json()
        if task["status"] == "done":
            break
        assert task["status"] != "failed", task["error"]
        sleep(.2)
    else:
        raise TimeoutError("drawing")
    body = dict(job_id=job, expected_head=head)
    start = monotonic()
    book = request(client, path + "/fragment-choices", **body)
    print("choice menu", len(book["fragments"]), round(monotonic()-start, 3), flush=True)
    return body, task["result"], book


def selections(trial, decisions):
    grouped = []
    for f in trial["families"]:
        for o in f["options"]:
            ids = [k for k in f["ids"] if decisions.get(k) == o["key"]]
            if ids:
                grouped.append(dict(family=f["key"], option=o["key"], ids=ids))
    assert sum(len(p["ids"]) for p in grouped) == len(decisions)
    return grouped


def commit(client, path, body):
    plan = request(client, path + "/preview", **body)
    saved = request(client, path + "/apply", expected_head=body["expected_head"],
                    preview_id=plan["preview_id"], confirmed=True)
    return saved["revision_id"], plan["strict"]["drawing_summary"]


def expected(k, small):
    return (1 if k == "012" else 2) if small else 1 + (int(k)-1) % 15 % 2


def run(client, output, small):
    name = "12" if small else "400"
    root = "/api/projects/" + request(client, "/api/projects", name="Synthetic " + name)["id"]
    core, values = series(name)
    raw = table(values)
    records = import_csv(raw.encode(), retain_unspecified=True)
    batch = client.post(root + "/imports?start=validate_only",
                        files={"file": ("demo.csv", raw, "text/csv")}).json()["batch_id"]
    path = root + "/batches/" + batch + "/drawing"
    body, trial, book = begin(client, root, path, core, None)
    if small:
        first, = book["fragments"]
        opposite, = [c for c in first["cuts"] if len(c["segments"][0]["atoms"]) == 1]
        option, = opposite["options_by_id"]["012"]
        head, _ = commit(client, path, dict(body, selections=selections(trial, {"012": option}), lock=True))
        body, trial, book = begin(client, root, path, core, head)
    families = {k: f["key"] for f in trial["families"] for k in f["ids"]}
    actions, choices, origin, state = [], {}, {}, {}
    for f in book["fragments"]:
        members = [r["id"] for r in f["rows"]]
        assert len({expected(k, small) for k in members if not small or k != "012"}) == 1
        length = 2 if small else expected(members[0], False)
        cut, = [c for c in f["cuts"] if len(c["segments"][0]["atoms"]) == length]
        for row in f["rows"]:
            k = row["id"]
            assert k not in origin
            origin[k] = f["id"], cut["id"]
            state[k] = row["state"]
        ids = list(cut["options_by_id"])
        actions.append(dict(fragment=f["id"], cut=cut["id"], ids=ids))
        for k in ids:
            choices[k], = cut["options_by_id"][k]
    assert len(actions) == (1 if small else 15)
    assert len(choices) == (11 if small else 400)
    if small:
        assert state["012"] == "protected" and "012" not in choices
    else:
        assert origin["001"] == origin["016"] != origin["002"]
    revision, summary = commit(client, path, dict(body, selections=selections(trial, choices), fragment_picks=actions))
    assert summary["fragment_picks"] == actions
    assert summary["verified"] == len(values) and len(summary["batch_sources"]) == len(choices)
    assert client.get(root).json()["project"]["head_id"] == revision
    reopened = client.get(root + "/revisions/" + revision + "/drawing-fragments?site=R1").json()
    assert not reopened["historical"] and reopened["assigned"] == len(records)
    with client.app.state.store.connection() as db:
        rules = decode(db.execute("SELECT data FROM revisions WHERE id=?", (revision,)).fetchone()[0])
        history = history_for(db, revision)
    by_id = {k: g for g in rules["groups"] for k in g["assignments"]}
    assert len(by_id) == len(records)
    # Independent of the menu and the matcher. The target is the linear
    # substituent on atom 3 of the fluorinated ring in this synthetic series.
    q = Chem.MolFromSmarts("Fc1cc(~*~*~*)ccc1~*")
    header = ["编号", "行号", "完整目标", "R3预期", "片段标识", "采用切口标识", "原批选组", "本行选项",
              "动作", "R1预期原子数", "R1原子", "R2原子", "R3原子", "真实切口键", "回拼", "逐位归属"]
    detail = []
    for row in records:
        k = row["id"]
        group = by_id[k]
        parts = group["assignments"][k]
        assert rebuild(group["core"], parts, input_key=row["key"]) == row["key"]
        proof = _trace_assignment(row, group)
        assert proof["status"] == "rebuilt" and not proof["missing_sites"]
        assert all(t["alignment"] == "unique" for t in proof["terms"])
        a, b, c = [next(t for t in proof["terms"] if t["slots"] == [slot]) for slot in ("R1","R2","R3")]
        source = Chem.MolFromSmiles(row["raw"])
        length = expected(k, small)
        matches = source.GetSubstructMatches(q, uniquify=False)
        assert any(set(a["atom_indices"]) == set(m[4:4+length]) and set(b["atom_indices"]) == set(m[4+length:7])
                   and set(c["atom_indices"]) == set(range(source.GetNumAtoms()))-set(m[:10]) for m in matches), k
        bond, = set(a["bond_indices"]) & set(b["bond_indices"])
        actual = source.GetBondWithIdx(bond)
        assert any({actual.GetBeginAtomIdx(), actual.GetEndAtomIdx()} == {m[3+length], m[4+length]}
                   and set(a["atom_indices"]) == set(m[4:4+length]) for m in matches), k
        assert k in history and (history[k].get("batch_source") == "按完整片段选择") == (k in choices)
        i = int(k)-1
        detail.append([k, row["line"], TAILS[0 if small else i%15], OTHERS[i if small else i//15],
                       origin[k][0], origin[k][1] if k in choices else "", families.get(k,""), choices.get(k,""),
                       "已填入" if k in choices else "锁定，保留原切口", length,
                       *[",".join(map(str, entry["atom_indices"])) for entry in (a,b,c)], bond, "一致", "一致"])
    with (output / (name+".tsv")).open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file,delimiter="\t")
        writer.writerow(header)
        writer.writerows(detail)
    result = dict(inputs=len(values), fragment_decisions=len(actions), filled=len(choices), states=dict(Counter(state.values())),
                  cuts=dict(Counter(expected(r["id"], small) for r in records)), verified=len(detail),
                  incorrect=0, reopened=reopened["assigned"])
    print(result, flush=True)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        app = create_app(Path(tmp))
        with TestClient(app, headers={"X-Markush-Request":"1"}) as client:
            secret = secrets.token_hex(24)
            app.state.store.add_user("replay", secret)
            request(client, "/api/login", username="replay", password=secret)
            results = [run(client, output, small) for small in (True,False)]
        (output/"summary.json").write_text(json.dumps(results, indent=2),encoding="utf8")


if __name__ == "__main__":
    main()
