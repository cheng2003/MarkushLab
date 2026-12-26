"""Account for inherited limitations independently of input reconstruction."""
from dataclasses import dataclass, field

from markush.substituents.fragments.split import prune_group_sub_definitions
from markush.substituents.matching.site_mapping import migrate_definitions
from .mutations import term_key, unresolved_limits


@dataclass
class Migration:
    definitions: set = field(default_factory=set)
    notes: list = field(default_factory=list)
    blocked: list = field(default_factory=list)
    risks: list = field(default_factory=list)
    distance: int = 0

    def finish_group(self, old, group, original_claims, claims, mapping, *, prune=True, owners=None):
        name = group["name"]
        migrated = migrate_definitions(old, group, mapping)
        # A hand-edited form may still carry the old definition verbatim.
        # Validate its sources against the new assignments without rewriting
        # the submitted definitions. Pruning replaces the group's list.
        checked = group if prune else dict(group)
        if prune or old.get("sub_definitions"):
            prune_group_sub_definitions(checked)
        if old["core"] == group["core"]:
            return

        previous_defs = {d["id"]:d for d in old.get("sub_definitions", ())}
        updated_defs = {d["id"]:d for d in checked.get("sub_definitions", ())}
        migrated &= updated_defs.keys()
        self.definitions.update((name, key) for key in migrated)
        if migrated:
            self.notes.append(f"{name} 已核对并迁移 {len(migrated)} 条人工子变量定义。")
        # Never silently prune the sources of a manual definition during a scaffold edit.
        for key, previous in previous_defs.items():
            if key in migrated or previous.get("source", "manual") != "manual":
                continue
            current = updated_defs.get(key)
            if (current is None or _sources(previous) - _sources(current)
                    or mapping and mapping.get(previous["site"]) != current["site"]):
                self.blocked.append(f"{name} 的 R{previous['site']} 人工拆分无法完整迁移，原定义仍保留在当前稿。"
                                    "请调整画法，或先单独核对并撤销该拆分。")
                break
        issues = unresolved_limits(old, group, original_claims, claims, owners=owners)
        for item in issues:
            title = f"权利要求 {item['claim_id']} 中的 {name}" if item["claim_id"] else name
            reason = f"{title}：{item['reason']}"
            if not item["invalid_before"] and (item["gained"] or item["lost"] and not item["invalid_after"]):
                self.blocked.append(reason + "请先核对允许组合，或单独修改限定。")
            else:
                self.risks.append(reason)
        if not issues:
            count = len(owners) if owners is not None else int(old.get("combinations") is not None) + sum(
                name in c.get("combinations", {}) for c in original_claims)
            if count:
                self.notes.append(f"{name} 已按原产物核对 {count} 处显式组合限定。")
        if mapping:
            ports = [f"R{k} → R{v}" for k, v in sorted(mapping.items()) if k != v]
            if ports:
                self.notes.append(f"{name} 位点对应为 " + "、".join(ports) + "。")

    def annotate(self, summary):
        if self.distance:
            summary["history_distance"] = self.distance
        if self.notes:
            summary["migrations"] = self.notes
        if self.blocked:
            summary["blocked_reasons"] = self.blocked
        summary["risks"].extend(self.risks)
        if self.risks or self.blocked or self.distance:
            summary["requires_confirmation"] = True
        return summary


def _sources(item):
    return {(term_key(fragment["smiles"]), key) for option in item["options"] for fragment in option["fragments"]
            for key in fragment.get("input_ids") or [None]}
