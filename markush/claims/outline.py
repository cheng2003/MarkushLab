"""Pure claim numbering and structure references, independent of Word rendering."""
import re

from markush.chemistry import atom_variable_count, core_site_labels
from markush.work import groups_for_claim


def structure_references(groups):
    formula_index = fixed_index = 0
    references = {}
    for group in groups:
        sites = sorted(set(map(int, re.findall(r"\[(?:\d+)?\*:(\d+)\]", group["core"]))))
        site_names = core_site_labels(group["core"])
        atom_sites = [f"X{site}" for site in range(1, atom_variable_count(group) + 1)]
        if sites or atom_sites:
            formula_index += 1
            references[group["name"]] = {
                "label": f"式（I-{formula_index}）", "kind": "formula",
                "sites": atom_sites + [f"R{site}" for site in sites],
                "display_sites": atom_sites + [site_names.get(site, f"R{site}") for site in sites],
                "site_labels": {str(site): site_names.get(site, f"R{site}") for site in sites},
            }
        else:
            fixed_index += 1
            references[group["name"]] = {"label": f"化合物（F{fixed_index}）", "kind": "fixed"}
    return references


def claim_content(rules, claim):
    text = f"根据权利要求 {claim['parent']} 所述的化合物" if claim.get("parent") else "一种具有下列通式之一的化合物"
    groups = groups_for_claim(rules, claim)
    return {"id": claim["id"], "lead": text, "title": claim.get("title", ""),
            "groups": [group["name"] for group in groups], "text": claim.get("text", "")}


def stage1_draft(rules):
    structures = structure_references(rules["groups"])
    numbers = {claim["id"]: number for number, claim in enumerate(rules["claims"], 1)}
    claims = []
    for claim in rules["claims"]:
        number = numbers[claim["id"]]
        parent = numbers.get(claim.get("parent"))
        subject = f"根据权利要求{parent}所述的化合物" if parent else "一种化合物"
        formulas = []
        fixed = []
        for group in groups_for_claim(rules, claim):
            name = group["name"]
            combos = allowed_combinations(group)
            if structures[name]["kind"] == "formula" and combos:
                formulas.append(name)
            elif structures[name]["kind"] == "fixed" and any(not combo for combo in combos):
                fixed.append(name)
        claims.append({"number": number, "subject": subject, "formulas": formulas, "fixed": fixed,
                       "title": claim.get("title", ""), "text": claim.get("text", ""),
                       "restricted": bool(claim.get("combinations"))})
    return {"structures": structures, "claims": claims}


def allowed_combinations(group):
    return group["combinations"] if group["combinations"] is not None else group["assignments"].values()
