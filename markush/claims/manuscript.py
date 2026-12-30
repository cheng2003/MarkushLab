"""Revision-bound writing projections. Text edits never mutate chemical rules or assignments."""
from markush.errors import InvalidInput
import re
import unicodedata
from collections import Counter
from copy import deepcopy
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import Field

from markush.agents.providers import workbuddy_sdk
from markush.chemistry import chain_length_sites, molecule
from markush.exports.chemdraw import word_available
from markush.contracts import Strict
from markush.projects.access import live_user
from .outline import stage1_draft
from .definitions import preferred_l3_sentence
from .body import stage1_claim_body
from .generalization import generalize_rules, load_rule_config
from .generalization_rules import read_rule_state
from markush.workspace_advice import can_advise, request_advice
from markush.storage import saved_manuscript, audit, decode, encode, fingerprint, now
from .upper_layering import complete_definitions, upper_candidates
from markush.substituents.review.handlers import bound_review, current_base, read_review_basis, stereo_preference
from markush.substituents.review.proof import assess_final, display_value
from markush.substituents.review.status import pending_count

SECTIONS = ("figures", "definition", "actual", "layers", "maximum", "preferred", "audit")
FRAGMENT = re.compile(r"片段 A[1-9]\d*")


class Basis(Strict):
    digest: str = Field(min_length=64, max_length=64)


class Edit(Basis):
    key: str = Field(min_length=1, max_length=250)
    action: Literal["write", "reset", "retain", "discard"]
    text: str | None = Field(None, max_length=20000)


class AuthorSelection(Basis):
    sections: list[str] = Field(min_length=1, max_length=len(SECTIONS))
    variables: list[str] = Field(default_factory=list, max_length=1000)
    editable: bool = Field(False, strict=True)


class Suggest(Basis):
    variable: str = Field(min_length=1, max_length=60)


def _chain_scope(column, domain):
    """Use the declared chain domain, not a generic alkyl or linker class."""
    low, high, degree = domain
    label = column["label"]
    counts = Counter()
    for value in column["values"]:
        if value["kind"] in {"repeat_zero", "single_bond", "hydrogen"}:
            n = 0
            value["display"] = "单键（重复次数为 0）" if degree == 2 else "氢"
        elif value["kind"] == "fragment" and (mol := molecule(value["value"])):
            n = mol.GetNumHeavyAtoms()
        else:
            continue
        if low <= n <= high:
            counts[n] += len(value["lines"])
    kind = "直链亚烷基" if degree == 2 else "直链烷基"
    zero = "单键" if degree == 2 else "氢"

    def describe(numbers):
        entries = [zero] if 0 in numbers else []
        positive = sorted(n for n in numbers if n)
        if positive:
            if len(positive) > 1 and positive[-1]-positive[0]+1 == len(positive):
                entries.append(f"C{positive[0]}-C{positive[-1]}{kind}")
            else:
                entries += [f"C{n}{kind}" for n in positive]
        return "或".join(entries)

    column.update(categories=[dict(name=describe([n]), count=counts[n]) for n in sorted(counts)],
                  nested=[], additions=[], children=[], uncovered=0, summary="")
    domain_values = set(range(low, high+1))
    clause = f"其中，{label}为{describe(domain_values)}。"
    preferred = ""
    if counts and set(counts) < domain_values:
        preferred = f"在一些实施方案中，{label}优选为{describe(counts)}。"
    return clause, preferred


def projection(data, rules, checked, config):
    """Keep the complete observed draft separate from optional abstractions."""
    draft = stage1_draft(rules)
    claims = stage1_claim_body(rules, draft)
    from markush.exports.fragment_layout import definition_graphics
    links, graphics = definition_graphics(claims, data["variables"], data.get("fragment_sets", ()))
    figures = {f["label"]: f for f in claims["fragments"]}
    groups = rules["groups"]
    columns = data["variables"]
    notes = []
    try:
        # Give the generalizer the exact nested figures shown on the page.
        # Otherwise its own peeling pass can reuse the same child label for
        # an unrelated branch. Never replace an explicitly split parent.
        existing = {g["name"] for g in groups if g.get("sub_definitions")}
        definitions = complete_definitions(
            [c for c in upper_candidates(rules) if c["group"] not in existing], [], groups=groups)
    except (ValueError, RuntimeError, IndexError, KeyError):
        definitions = []
        notes.append("部分片段的嵌套分层未能完成，已保留完整取值。")
    try:
        generation = generalize_rules(rules, definitions, rule_config=config)
    except (ValueError, RuntimeError, IndexError, KeyError):
        generation = {"groups": [], "summary": {}}
        notes.append("本稿未能完成规则概括。仍可核对全部实际取值。")
    reports = {(g["group"], v["variable"]): v for g in generation["groups"] for v in g["variables"]}
    blocks, ordinals = [], Counter()

    def append(section, stem, text, keys=(), *, source=None, context=(), guarded=()):
        ordinals[stem] += 1
        key = f"{stem}:{ordinals[stem]}"
        blocks.append(dict(key=key, section=section, system=text, text=text, columns=list(keys),
                           basis=fingerprint(encode([text, context])), manual=False,
                           source=source, guarded=list(guarded)))

    manifest = []
    for index, block in enumerate(claims["body"]):
        if block["kind"] != "text":
            manifest.append(dict(kind=block["kind"], index=index))
            continue
        text = block["text"]
        group = block.get("fragment_edit", {}).get("group")
        possible = [c for c in columns if not group or c["group"] == group]
        linked = [c for c in possible if re.search(r"(?<![A-Za-z0-9])"+re.escape(c["label"])+
                                                  r"(?![A-Za-z0-9])", text)]
        keys = [c["key"] for c in linked]
        stem = ":".join(["definition", block.get("claim_id", ""), block.get("role", ""),
                         fingerprint(encode(keys))[:12]])
        context = [[c["group"], c["slot"], c["label"], [v["term"] for v in c["values"]]] for c in linked]
        context.extend([figures[ref]["smiles"] for ref in FRAGMENT.findall(text) if ref in figures])
        guarded = [c["label"] for c in linked] + list(block.get("text_fragments") or {})
        append("definition", stem, text, keys, source=index, context=context, guarded=guarded)
        if index in links:
            blocks[-1]["ring_reference"] = links[index]
        manifest.append(dict(kind="paragraph", key=blocks[-1]["key"]))

    chains = {g["name"]: chain_length_sites(molecule(g["core"])) for g in groups}
    for column in columns:
        key, group, slot, label = (column[name] for name in ("key", "group", "slot", "label"))
        report = reports.get((group, label), {})
        categories = report.get("l3_categories", [])
        nested = [d for d in definitions if d["group"] == group and slot == f"R{d['site']}"]
        # New skeletal abbreviations change what is printed, not the evidence
        # for adding generalizations, example suggestions or preferred clauses.
        eligible = []
        for value in column["values"]:
            value["display"] = display_value(value)
            if value["display"] and not (value["kind"] == "fragment" and value["text"]):
                eligible.append(value)
        observed = {value["display"] for value in eligible}
        additions = list(dict.fromkeys(name for cat in categories for name in cat.get("suggest", [])
                                       if name not in observed))
        column.update(categories=[dict(name=c["name"], count=c["matched_count"]) for c in categories],
                      additions=additions, nested=nested, uncovered=len(report.get("uncovered", [])),
                      summary=report.get("l3_sentence", ""), children=report.get("sub_variables", []))
        # Only display the report's own structures and source IDs. This list is
        # not part of the text context, the editing basis or the model request.
        column["uncovered_items"] = [
            {"smiles": item["smiles"], "ids": item["input_ids"]}
            for item in report.get("uncovered", []) if item.get("smiles")
        ]
        context = [group, slot, label, [item["term"] for item in column["values"]]]
        chain = chains[group].get(int(slot[1:])) if slot.startswith("R") else None
        if chain:
            clause, preferred = _chain_scope(column, chain)
            append("maximum", "maximum:"+key, clause, [key], context=context, guarded=[label])
            if preferred:
                append("preferred", "preferred:"+key, preferred, [key], context=context, guarded=[label])
            continue
        clause = report.get("l1_clause")
        children = [c["l1_clause"] for c in column["children"] if c.get("l1_clause")]
        if slot.startswith("X") and observed:
            domains = groups[int(key.split("/")[0])].get("atom_choices") or {}
            clause = label+"选自"+"、".join(domains.get(slot) or sorted(observed))
        if clause:
            append("maximum", "maximum:"+key, "其中，"+"；".join([clause, *children])+"。", [key],
                   context=context, guarded=[label])
        if nested:
            for i, candidate in enumerate(nested):
                names = candidate["variables"]
                append("layers", f"layers:{key}:{i}",
                       f"在一些实施方案中，{label}可为下列基团，其中{'、'.join(names)}的取值如下所示。",
                       [key], context=[context, candidate["scaffold"], names], guarded=[label, *names])
                blocks[-1]["nested"] = i
        # An observed category is never replaced by an unsupported suggestion.
        ordered = sorted(categories, key=lambda c: (-c["matched_count"], c["name"]))
        if len(ordered) > 1:
            text = preferred_l3_sentence(report, [ordered[0]["name"]])
        else:
            text = ""
        if not text and observed:
            words = [v["display"] for v in eligible if
                     v["kind"] not in {"absent", "unresolved", "single_bond", "double_bond", "repeat_zero"}]
            if words:
                text = f"在一些实施方案中，{label}优选为"+"或".join(sorted(set(words), key=lambda w: (-sum(len(v["lines"]) for v in eligible if v["display"] == w), w))[:3])+"。"
        if not text and report.get("l3_sentence"):
            text = report["l3_sentence"]
        if text:
            append("preferred", "preferred:"+key, text, [key], context=context, guarded=[label])

    from .relations import observed_relations
    for relation in observed_relations(groups, columns, data["rows"]):
        keys = relation["keys"]
        kind, mapping = (("joint", relation["joint"]) if "joint" in relation else ("multiplicity", relation["counts"]))
        append("preferred", kind+":"+fingerprint(encode(keys))[:16], relation["text"], keys,
               context=[mapping, [c["source_digest"] for c in columns if c["key"] in keys]],
               guarded=relation["labels"])
        blocks[-1][kind] = mapping

    scope = checked.get("draft_scope") or {}
    check = dict(status=checked["validation"]["status"], restored=len(checked["verified_ids"]),
                 covered=len(scope.get("covered_ids", [])),
                 complete=bool(scope.get("complete")) and not scope.get("work_limited"),
                 extra=scope.get("extra_count"), examples=len(scope.get("extra_examples") or []),
                 pending=pending_count(data["rows"]),
                 skipped=data["counts"]["skipped"],
                 text_audit=claims["text_audit"], review=scope.get("review", []))
    output = dict(data, blocks=blocks, manifest=manifest, definition_graphics=graphics, engine={**draft, **claims}, check=check,
                  generalization=generation["summary"], notes=notes, word_available=word_available(),
                  agent=can_advise("examples"))
    if any(v.get("ring") for c in columns for v in c["values"]):
        from markush.substituents.review.joint_values import display_columns, ring_note
        for column in columns:
            for value in column["values"]:
                if value.get("ring"):
                    value["ring_note"] = ring_note(value["ring"])
        # The editor and text anchors retain real ports. Preview and Word use
        # the same joint rendering, including when one source slot is selected.
        output["actual_columns"] = [
            dict(key=c["key"], group=c["group"], label=c["label"],
                 members=[c["key"].split("/")[0]+"/"+slot for slot in c.get("slots", [c["slot"]])],
                 values=[{k: v[k] for k in ("id", "lines", "ids", "kind", "text", "display", "value", "direction", "ring") if k in v}
                         for v in c["values"]])
            for c in display_columns(columns)]
    return output


# Existing callers may still use the original workspace helper.
_saved = saved_manuscript


def preview_edits(plan, records, decisions, manual, root):
    """Run the same paragraph identity checks as the eventual working draft."""
    rules, checked = plan["rules"], plan["outcome"]
    data = bound_review(records, rules, checked, decisions)
    predicted = projection(data, rules, checked, load_rule_config(root))
    blocks = {b["key"]: b for b in predicted["blocks"]}
    affected = []
    for key, previous in manual.items():
        block = blocks.get(key)
        if not block or block["basis"] != previous["basis"]:
            affected.append(dict(key=key, previous=previous["text"][:180], system=block["system"][:180] if block else ""))
    return dict(preserved=len(manual)-len(affected), affected=affected)


def compose(view, revision, serial, saved):
    by_key = {block["key"]: block for block in view["blocks"]}
    view.update(serial=serial, revision=revision, orphans=[])
    for key, previous in saved.items():
        block = by_key.get(key)
        if not block:
            view["orphans"].append(dict(key=key, **previous))
        elif previous["basis"] == block["basis"]:
            block.update(text=previous["text"], manual=True)
        else:
            block["conflict"] = previous
    view["digest"] = fingerprint(encode([revision, serial, view["digest"], view["check"],
                                         [(b["key"], b["basis"]) for b in view["blocks"]]]))
    return view


def check_text(block, text):
    value = (text or "").strip()
    if not value or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff or ord(c) in (65534, 65535) for c in value):
        raise InvalidInput("请输入单段文字，不可包含控制字符或换行。")
    if block["section"] == "definition" and value != block["system"]:
        def anchors(raw):
            normal = unicodedata.normalize("NFKC", raw)
            positions = re.findall(r"(?<![A-Za-z0-9])(?:R|X|L|Y|Z)\s*\d+[A-Za-z]*", normal)
            negatives = re.findall(r"不(?:得|能|可|应)?(?:为|含|包括|包含|选自|具有|是|属于|等于)|"
                                   r"排除|除外|以外|除去|不含有|非选自|不得选|≠", re.sub(r"\s+", "", normal))
            return positions, negatives
        if anchors(block["system"]) != anchors(value):
            raise InvalidInput("变量引用或排除条件发生变化，请先在通式和变量定义中核对。")
    if FRAGMENT.findall(block["system"]) != FRAGMENT.findall(value):
        raise InvalidInput("结构图引用的名称、数量或顺序有变化。请保留片段标记，或返回取代基核对修改。")
    guarded = sorted(set(filter(None, block["guarded"])), key=lambda name: (-len(name), name))
    if guarded:
        markers = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, guarded)) + r")(?![A-Za-z0-9])")
        expected, actual = markers.findall(block["system"]), markers.findall(value)
        if (expected != actual if block["section"] == "definition" else not set(expected) <= set(actual)):
            raise InvalidInput("变量或已列取值的名称、数量或顺序发生变化，请在取代基核对中修改对应结构。")
    return value


def adjusted(view, saved, body):
    block = next((b for b in view["blocks"] if b["key"] == body.key), None)
    edits = deepcopy(saved)
    if body.action == "discard" and any(o["key"] == body.key for o in view["orphans"]):
        del edits[body.key]
    elif not block:
        raise InvalidInput("找不到当前段落，请重新读取。")
    elif body.action == "reset":
        edits.pop(body.key, None)
    else:
        if body.action == "retain" and block.get("conflict"):
            value = block["conflict"]["text"]
        elif body.action == "write":
            value = body.text
        else:
            raise InvalidInput("请选择有效的冲突处理方式。")
        value = check_text(block, value)
        if value == block["system"]:
            edits.pop(body.key, None)
        else:
            edits[body.key] = dict(basis=block["basis"], text=value, system=block["system"])
    return edits


def selected_content(view, request):
    sections, keys = set(request.sections), set(request.variables)
    columns = [c for c in view["variables"] if c["key"] in keys]
    if (len(sections) != len(request.sections) or not sections <= set(SECTIONS)
            or len(keys) != len(request.variables) or len(keys) != len(columns)):
        raise InvalidInput("导出范围包含重复或失效的选项。")
    if not columns and (sections & {"layers", "actual", "preferred", "maximum"} or
                        ("audit" in sections and view["variables"])):
        raise InvalidInput("请勾选要导出的变量。")
    blocks = [b for b in view["blocks"] if b["section"] in sections and
              (b["section"] == "definition" or set(b["columns"]) <= keys)]
    if any("conflict" in b for b in blocks) or (blocks and view["orphans"]):
        raise HTTPException(409, "有尚未处理的人工段落，请先比较并选择保留方式。")
    for section in sections & {"layers", "preferred", "maximum", "definition"}:
        if not any(b["section"] == section for b in blocks):
            raise InvalidInput("所选范围没有对应的正文内容，请调整选项。")
    for block in blocks:
        if block.get("manual"):
            check_text(block, block["text"])
    return sections, columns, blocks



def advise(column, before_send):
    choices = column["additions"][:32]
    if not choices:
        raise InvalidInput("这一位暂无规则库支持的扩展示例，可以自行调整范围段落。")
    if not can_advise("examples"):
        raise HTTPException(409, "模型服务未接入。可继续使用规则概括。")
    facts = dict(categories=column["categories"], candidates=dict(enumerate(choices)))
    prompt = ("从规则库备选中选择最多三个适合优先人工复核的同类扩展示例。"
              "只返回 JSON 对象 {\"indices\":[0],\"reason\":\"中文简述\"}。"
              "只可引用给出的数字索引。不得声称额外示例已经合成或已获覆盖。"+encode(facts))

    def validate(response):
        indices = response.get("indices") if isinstance(response, dict) else None
        if (isinstance(indices, list) and set(response) == {"indices", "reason"} and 0 < len(indices) <= 3 and
                all(type(i) is int and 0 <= i < len(choices) for i in indices)
                and len(set(indices)) == len(indices) and isinstance(response.get("reason"), str)
                and 0 < len(response["reason"]) <= 400):
            return dict(choices=[choices[i] for i in indices], reason=response["reason"], model=workbuddy_sdk.MODEL)

    result = request_advice(
        prompt, before_send, validate, correction=" 请修正索引和输出格式。",
        unavailable="未能完成模型调用。原稿和扩展示例已保留。",
        invalid="未获得可验证的 AI 建议，原稿及规则库候选均已保留。", stale="稿件版本已变化，请重新读取。",
    )
    if "warning" in result:
        raise HTTPException(503, result["warning"])
    return result


def install_manuscript(api, edits, current, access, scoped, word_attachment):
    store = edits.store
    base = "/api/projects/{project}/revisions/{revision}/workspace/manuscript"

    def current_row(db, project, revision, user):
        return current_base(db, project, revision, user, access, scoped, "稿件版本已变化，请重新读取。")

    def snapshot(db, project, revision, user):
        row = current_row(db, project, revision, user)
        batch = row["batch_id"]
        records, rules, checked, decisions = read_review_basis(db, project, revision, row, edits.assessments, scoped)
        serial, saved = saved_manuscript(db, project, batch, revision)
        history = db.execute("""SELECT serial,created FROM workspace_manuscripts
            WHERE project_id=? AND batch_id=? AND revision_id=? ORDER BY serial DESC LIMIT 25""",
                             (project, batch, revision)).fetchall()
        return row, batch, records, rules, checked, decisions, serial, saved, history, read_rule_state(db)[0]

    def present(revision, state, body=None):
        row, batch, records, rules, checked, decisions, serial, saved, history, config = state
        data = bound_review(records, rules, checked, decisions)
        view = projection(data, rules, checked, config)
        view.update(history=[dict(item) for item in history], batch=batch, reviewed=bool(row["reviewed_at"]))
        compose(view, revision, serial, saved)
        assess_final(view, set(checked.get("draft_scope", {}).get("covered_ids", [])))
        if body is not None and body.digest != view["digest"]:
            raise HTTPException(409, "结构、核验或文字内容已有更新，请重新载入后再操作。")
        return view, saved

    def read(project, revision, user, body=None):
        with store.connection() as db:
            db.execute("BEGIN")
            state = snapshot(db, project, revision, user)
        return present(revision, state, body)

    def verify(db, project, revision, user, view, writing=False):
        current_version = current_row(db, project, revision, user)
        if writing and current_version["reviewed_at"]:
            raise HTTPException(409, "此稿已审核，请建立新版本后再编辑正文。")
        if stereo_preference(db, project, view["batch"]) != view["stereo_preference"]:
            raise HTTPException(409, "本批构型提醒已调整，请重新读取。")
        if saved_manuscript(db, project, view["batch"], revision)[0] != view["serial"]:
            raise HTTPException(409, "另一窗口刚刚保存了正文，请先重新读取。")
        return True

    def commit(project, revision, user, view, updated, action):
        with store.connection(write=True) as db:
            verify(db, project, revision, user, view, True)
            db.execute("""INSERT INTO workspace_manuscripts(project_id,batch_id,revision_id,actor,created,edits)
                          VALUES(?,?,?,?,?,?)""", (project, view["batch"], revision, user["id"], now(), encode(updated)))
            audit(db, project, user["id"], action, revision)
            # Freeze this write's own serial, history and basis before another writer can move the head.
            state = snapshot(db, project, revision, user)
        return present(revision, state)[0]

    @api.get(base)
    def manuscript(project: str, revision: str, user=Depends(current)):
        return read(project, revision, user)[0]

    @api.post(base+"/edit")
    def write(project: str, revision: str, body: Edit, user=Depends(current)):
        view, saved = read(project, revision, user, body)
        return commit(project, revision, user, view, adjusted(view, saved, body), "workspace.manuscript.edit")

    @api.post(base+"/history/{serial}")
    def restore(project: str, revision: str, serial: int, body: Basis, user=Depends(current)):
        view, _ = read(project, revision, user, body)
        with store.connection() as db:
            verify(db, project, revision, user, view, True)
            selected = db.execute("""SELECT edits FROM workspace_manuscripts
                WHERE project_id=? AND batch_id=? AND revision_id=? AND serial=?""",
                                  (project, view["batch"], revision, serial)).fetchone()
        if not selected:
            raise HTTPException(404, "当前结构版本中找不到这份文字记录。")
        return commit(project, revision, user, view, decode(selected["edits"]), "workspace.manuscript.restore")

    @api.post(base+"/suggest")
    def suggest(project: str, revision: str, body: Suggest, user=Depends(current)):
        view, _ = read(project, revision, user, body)
        column = next((c for c in view["variables"] if c["key"] == body.variable), None)
        if not column:
            raise InvalidInput("请选择本稿的变量。")

        def authorized():
            with store.connection() as db:
                return verify(db, project, revision, user, view)

        result = advise(column, authorized)
        authorized()
        return result

    @api.post(base+"/word")
    def export(project: str, revision: str, body: AuthorSelection, user=Depends(current)):
        from markush.exports.manuscript import render
        view, _ = read(project, revision, user, body)
        selected = selected_content(view, body)
        data, mode = render(view, *selected, editable=body.editable)
        response = word_attachment(data, f"working-draft-{revision[:12]}", mode)
        with store.connection(write=True) as db:
            verify(db, project, revision, live_user(db, user["id"]), view)
            audit(db, project, user["id"], "workspace.manuscript.export", revision+" "+",".join(body.sections))
        return response

    def working_copy(project, revision, user, chemdraw, fallback, expected_serial):
        view, _ = read(project, revision, user)
        if view["serial"] != expected_serial:
            raise HTTPException(409, "人工文字已变化，请重新读取。")
        sections = list(dict.fromkeys(["figures", "definition", *(b["section"] for b in view["blocks"]
                                                                 if b["manual"] or b.get("conflict"))]))
        selection = AuthorSelection(digest=view["digest"], sections=sections,
                                    variables=[c["key"] for c in view["variables"]],
                                    editable=chemdraw and (view["word_available"] or not fallback))
        return export(project, revision, selection, user)

    return working_copy
