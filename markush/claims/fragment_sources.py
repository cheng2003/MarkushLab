"""Track fragment references and the source inputs for each occurrence in a claim."""

from markush.export import resolve_hook
import re
from collections import defaultdict

from rdkit import Chem

from markush.chemistry import LINKED_R_VALUE, core_site_labels, fragment_endpoint_order, molecule
from markush.substituents.notation import fragment_sites
from markush.revisions.mutations import combo_key
from .definitions import FRAGMENT_REFERENCE, claim_display_parts
from .review_policy import option_values


def claim_fragment_size_class(fragment, sites):
    if fragment is None:
        return "compact"
    heavy_atoms = fragment.GetNumHeavyAtoms()
    rings = fragment.GetRingInfo().NumRings()
    if heavy_atoms >= 23 or rings >= 5 or len(sites) >= 3:
        return "extra"
    if heavy_atoms >= 16 or (heavy_atoms >= 12 and rings >= 3):
        return "large"
    atom_labels = sum(
        atom.GetAtomicNum() not in (0, 1, 6) or atom.GetFormalCharge() != 0 or atom.GetIsotope() != 0
        for atom in fragment.GetAtoms()
    )
    stereo = any(
        atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for atom in fragment.GetAtoms()
    ) or any(bond.GetStereo() != Chem.BondStereo.STEREONONE for bond in fragment.GetBonds())
    if heavy_atoms >= 10 or rings >= 2 or atom_labels >= 4 or stereo or len(sites) > 1:
        return "medium"
    return "compact"


def figure_index(labels):
    return {
        label: {
            "label": label,
            "smiles": smiles,
            "sites": fragment_sites(smiles),
            "end_order": fragment_endpoint_order(smiles),
        }
        for smiles, label in labels.items()
    }


class FragmentSources:
    """Keep global figure identity separate from claim-local editing provenance."""

    def __init__(self, rules):
        self.labels = {}
        self.linked_figures = set()
        self.fragment_inputs = defaultdict(dict)
        self.occurrence_inputs = defaultdict(dict)
        self.group_labels = {g["name"]: core_site_labels(g["core"]) for g in rules["groups"]}
        self.sub_figure_meta = {}
        self.active_sub_definitions = []

    def record_definitions(self, combined, claim, group, reference):
        name = group["name"]
        by_id = {item.get("id"): item for item in combined}
        for defn in combined:
            variables = defn.get("variables", [f"R{defn['site']}a"])
            parent = by_id.get(defn.get("parent_id")) if defn.get("parent_id") else None
            meta_base = {
                "sub_definition_id": defn.get("id"),
                "sub_group": name,
                "sub_site": defn["site"],
                "sub_variables": variables,
                "sub_manual": defn.get("source") == "manual",
            }
            if parent:
                meta_base["sub_parent_variable"] = parent["variables"][defn["parent_index"]]
            self.sub_figure_meta[defn["figure"]] = {**meta_base, "sub_role": "template"}
            for option in defn["options"]:
                ids = [identifier for frag in option["fragments"] for identifier in frag.get("input_ids", [])]
                for identifier in ids:
                    self.fragment_inputs[defn["figure"]][identifier] = None
                    self.occurrence_inputs[claim["id"], name, defn.get("id"), None, defn["figure"]][
                        identifier
                    ] = None
                for value in option_values(option):
                    if value:
                        self.sub_figure_meta.setdefault(value, {**meta_base, "sub_role": "value"})
                        for identifier in ids:
                            self.fragment_inputs[value][identifier] = None
                            self.occurrence_inputs[claim["id"], name, defn.get("id"), None, value][
                                identifier
                            ] = None
            if defn.get("source") == "manual" and defn.get("id"):
                site_names = core_site_labels(group["core"])
                self.active_sub_definitions.append(
                    {
                        "id": defn["id"],
                        "group": name,
                        "formula_label": reference["label"],
                        "site": defn["site"],
                        "site_label": (
                            parent["variables"][defn["parent_index"]]
                            if parent
                            else site_names.get(defn["site"], f"R{defn['site']}")
                        ),
                        "parent_id": defn.get("parent_id"),
                        "variables": variables,
                        "figure": defn["figure"],
                        "matched_count": sum(len(option["fragments"]) for option in defn["options"]),
                        "display_mode": defn.get("display_mode", "independent"),
                    }
                )

    def assign_inputs(self, rules, matched_formulas, figures, body):
        # A global figure may share a SMILES with a text occurrence in a
        # different formula. Keep editing provenance separate from image IDs.
        text_occurrences = {
            (block["claim_id"], location["group"], location.get("split_id"), location.get("linked_site"), entry["smiles"])
            for block in body
            if (location := block.get("fragment_edit"))
            for entry in block.get("text_fragments", {}).values()
        }
        inputs = []
        fragment_site_names = {}
        for number, reference, group, matches in matched_formulas:
            group_site_names = {str(k): v for k, v in core_site_labels(group["core"]).items()}
            assignments = defaultdict(list)
            written = defaultdict(list)
            for combo in matches:
                written[combo_key(combo)].append(combo)
            for identifier, combo in group["assignments"].items():
                for key in written.get(combo_key(combo), ()):
                    assignments[key].append(identifier)
                    for part in key:
                        value = match[2] if (match := LINKED_R_VALUE.fullmatch(part)) else part
                        linked_site = int(match[1][1:]) if match else None
                        claim_id = rules["claims"][number - 1]["id"]
                        occurrence = (claim_id, group["name"], None, linked_site, value)
                        self.occurrence_inputs[occurrence][identifier] = None
                        if occurrence in text_occurrences:
                            continue
                        self.fragment_inputs[value][identifier] = None
                        if group_site_names and value not in fragment_site_names:
                            fragment_site_names[value] = group_site_names
            by_clause = defaultdict(list)
            for combo, clause in matches.items():
                by_clause[clause].extend(assignments.get(combo, ()))
            inputs.extend(
                (str(number), reference["label"], clause, "、".join(dict.fromkeys(identifiers)))
                for clause, identifiers in by_clause.items()
                if identifiers
            )
        for figure in figures.values():
            if figure["smiles"] in self.linked_figures:
                figure["linked_value"] = True
            if meta := self.sub_figure_meta.get(figure["smiles"]):
                figure.update(meta)
            if names := fragment_site_names.get(figure["smiles"]):
                figure["site_labels"] = names
            figure["input_ids"] = list(self.fragment_inputs[figure["smiles"]])
            figure["size"] = resolve_hook("claim_fragment_size_class", claim_fragment_size_class)(molecule(figure["smiles"]), figure["sites"])
        return inputs

    def occurrence(self, block, smiles):
        location = block["fragment_edit"]
        name = location["group"]
        key = (block["claim_id"], name, location.get("split_id"), location.get("linked_site"), smiles)
        return {
            "site_labels": self.group_labels[name],
            "input_ids": list(self.occurrence_inputs.get(key, ())),
        }

    def bind_occurrences(self, body, figures, issues):
        for block in body:
            if tf_map := block.get("text_fragments"):
                for entry in tf_map.values():
                    entry.update(self.occurrence(block, entry["smiles"]))
            if block.get("role") in {"limit", "choice", "choice-heading", "subchoice"}:
                text = block["text"]
                references_in_text = [
                    label
                    for sequence in FRAGMENT_REFERENCE.findall(text)
                    for label in re.split("[、或]", sequence)
                ]
                if not references_in_text:
                    continue
                parts = resolve_hook("claim_display_parts", claim_display_parts)(text, figures)
                structures = [entry for part in parts for entry in part.get("structures", ())]
                displayed_text = "".join(
                    part["text"]
                    if "text" in part
                    else "".join(entry["label"] + entry["separator"] for entry in part["structures"])
                    for part in parts
                )
                if displayed_text != text or [entry["label"] for entry in structures] != references_in_text:
                    issues.append(f"正文中 {references_in_text[0]} 所在限定的片段插图或顺序与文字不一致。")
                else:
                    block["display_parts"] = parts
                    if "fragment_edit" in block:
                        block["fragment_sources"] = {
                            label: self.occurrence(block, figures[label]["smiles"])
                            for label in references_in_text
                        }
