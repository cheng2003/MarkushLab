"""Propose and verify upper definitions for observed substituents at confirmed R sites."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
import re
from rdkit import Chem

from markush.case_retrieval import normal_text
from markush.chem.branches import HYDROGEN, UPPER_PORT, canonical, join_branch, normalized_fragment
from markush.chemistry import LINKED_R_VALUE, atom_variable_positions, core_site_labels, linked_r_layout, molecule
from markush.documents.ocr import render_pages
from markush.documents.pdf_quality import PDF_TEXT_VERSION
from markush.storage import decode, digest
from .review_policy import MAX_DEFINITIONS, ReviewConflict, option_values


MAX_CANDIDATES = 24
RANGE_SOURCE_REVIEW = "宽范围建议涉及尚未回查原件的 OCR 摘录，正文采用本案已列结构。请核对原件后再决定范围。"


def split_branches(fragment, original, variable_port=UPPER_PORT):
    """Keep the mother-core attachment and verify each cut by joining it again."""
    prior_ports = {atom.GetAtomMapNum() for atom in fragment.GetAtoms() if not atom.GetAtomicNum()}
    for bond in fragment.GetBonds():
        if (bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE
                or not bond.GetBeginAtom().GetAtomicNum() or not bond.GetEndAtom().GetAtomicNum()):
            continue
        try:
            pieces = Chem.FragmentOnBonds(fragment, [bond.GetIdx()], dummyLabels=[(0, 0)])
            for atom in pieces.GetAtoms():
                if not atom.GetAtomicNum() and not atom.GetAtomMapNum():
                    atom.SetAtomMapNum(variable_port)
            first, second = Chem.GetMolFrags(pieces, asMols=True)
            if not any(atom.GetAtomMapNum() == 1 for atom in first.GetAtoms()):
                first, second = second, first
            if first.GetNumHeavyAtoms() < 2:
                continue
            if not prior_ports <= {atom.GetAtomMapNum() for atom in first.GetAtoms() if not atom.GetAtomicNum()}:
                continue
            if join_branch(first, second) != original:
                continue
            base = join_branch(first, HYDROGEN[variable_port])
            if base:
                yield canonical(first), canonical(second), base
        except (ValueError, RuntimeError):
            continue


def category_for(base):
    """Offer a bounded category for uncomplicated hydrocarbon/alkoxy/cycloalkyl groups."""
    mol = molecule(base)
    port = next(atom for atom in mol.GetAtoms() if not atom.GetAtomicNum())
    root = port.GetNeighbors()[0]
    elements = [atom.GetAtomicNum() for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1]
    size = elements.count(6)
    if not 1 <= size <= 6 or any(bond.GetBondType() != Chem.BondType.SINGLE for bond in mol.GetBonds()):
        return None
    if any(atom.GetFormalCharge() or atom.GetIsotope() for atom in mol.GetAtoms()):
        return None
    rings = mol.GetRingInfo().NumRings()
    if rings == 0:
        if root.GetAtomicNum() == 8 and elements.count(8) == 1 and size + 1 == len(elements):
            return {"name": "烷氧基", "carbons": size, "min_carbons": 1}
        if root.GetAtomicNum() == 6 and size == len(elements):
            return {"name": "烷基", "carbons": size, "min_carbons": 1}
    elif rings == 1 and root.GetAtomicNum() == 6 and root.IsInRing() and size == len(elements) and 3 <= size <= 6:
        if len(mol.GetRingInfo().AtomRings()[0]) == size:
            return {"name": "环烷基", "carbons": size, "min_carbons": 3}
    return None


def observed_sites(group):
    core = molecule(group["core"])
    if core is None:
        return
    try:
        linked_sites = {int(site[1:]) for site in linked_r_layout(core)}
    except ValueError:
        return
    port_neighbors = {atom.GetAtomMapNum(): atom.GetNeighbors()[0].GetIdx()
                      for atom in core.GetAtoms() if atom.GetAtomicNum() == 0
                      and atom.GetAtomMapNum() and atom.GetDegree() == 1
                      and atom.GetAtomMapNum() not in linked_sites}
    by_atom = {atom.GetIdx(): f"X{site}" for site, atom in
               atom_variable_positions(core, group.get("x_sites") or int(group.get("x1", False)),
                                       atom_choices=group.get("atom_choices")).items()}
    by_site = defaultdict(lambda: defaultdict(dict))
    mixed_sites = set(linked_sites)
    allowed = group["combinations"]
    allowed = {tuple(sorted(parts)) for parts in allowed} if allowed is not None else None
    for identifier, combination in group["assignments"].items():
        if allowed is not None and tuple(sorted(combination)) not in allowed:
            continue
        for part in combination:
            if part.startswith("X") or LINKED_R_VALUE.fullmatch(part):
                continue
            mol = molecule(part)
            ports = [atom.GetAtomMapNum() for atom in mol.GetAtoms() if not atom.GetAtomicNum()] if mol else []
            if len(ports) != 1 or ports[0] not in port_neighbors:
                mixed_sites.update(ports)
                continue
            value = normalized_fragment(part)
            if value is not None:
                site, = ports
                by_site[site][canonical(value)].setdefault(part, []).append(identifier)
    for site, entries in sorted(by_site.items()):
        if site not in mixed_sites and port_neighbors[site] not in by_atom:
            yield site, entries


def double_branch_options(singles):
    """Remove a second distinct branch, retaining only observed value pairs."""
    pairs = defaultdict(dict)
    for single, entries in singles.items():
        for scaffold, second, capped in split_branches(molecule(single), single, variable_port=3):
            for original, first in entries.items():
                pairs[scaffold].setdefault(original, (first, second))
            for original, first in singles.get(capped, {}).items():
                pairs[scaffold].setdefault(original, (first, None))
    verified = {}
    for scaffold, values in pairs.items():
        if not all(len(set(column)) > 1 for column in zip(*values.values())):
            continue
        original_values = {}
        for original, branches in values.items():
            try:
                rebuilt = scaffold
                for port, branch in enumerate(branches, UPPER_PORT):
                    rebuilt = join_branch(molecule(rebuilt), molecule(branch) if branch else HYDROGEN[port])
                    if not rebuilt:
                        break
                if rebuilt == original:
                    original_values[original] = branches
            except (ValueError, RuntimeError):
                continue
        if original_values and all(len(set(column)) > 1 for column in zip(*original_values.values())):
            verified[scaffold] = original_values
    return verified


def named_definition(candidate, offset=0, *, reserved=()):
    from markush.substituents.fragments.nested_peeling import sub_layer_name

    drawn = molecule(candidate["scaffold"])
    variables = []
    count = len(option_values(candidate["options"][0]))
    while len(variables) < count:
        offset += 1
        name = sub_layer_name(f"R{candidate['site']}", offset)
        if name not in reserved:
            variables.append(name)
    for atom in drawn.GetAtoms():
        port = atom.GetAtomMapNum()
        if UPPER_PORT <= port < UPPER_PORT + len(variables):
            atom.SetProp("atomLabel", variables[port - UPPER_PORT])
    figure = Chem.MolToCXSmiles(drawn, Chem.SmilesWriteParams(), Chem.CXSmilesFields.CX_ATOM_LABELS)
    return {**candidate, "figure": figure, "variables": variables}


def upper_candidates(rules):
    candidates = []
    for group in rules["groups"]:
        for site, entries in observed_sites(group):
            if len(entries) < 2:
                continue
            singles = defaultdict(dict)
            for original in sorted(entries):
                mol = molecule(original)
                if mol.GetNumHeavyAtoms() > 90:
                    continue
                for scaffold, branch, base in split_branches(mol, original):
                    singles[scaffold].setdefault(original, branch)
                    if base in entries:
                        singles[scaffold][base] = None
            options = {scaffold: {original: (branch,) for original, branch in values.items()}
                       for scaffold, values in singles.items() if len(values) >= 2}
            if not any(len(values) == len(entries) for values in options.values()):
                options.update(double_branch_options(singles))
            site_candidates = []
            for scaffold, values in options.items():
                drawn = molecule(scaffold)
                single = len(next(iter(values.values()))) == 1
                category = category_for(join_branch(drawn, HYDROGEN[UPPER_PORT])) if single else None
                variants = []
                for original, branches in sorted(values.items(), key=lambda item: (any(item[1]), item[0])):
                    fields = {"value": branches[0]} if single else {"values": list(branches)}
                    variants.append({**fields, "fragments": [
                        {"smiles": part, "input_ids": identifiers} for part, identifiers in entries[original].items()]})
                site_candidates.append(named_definition({
                    "group": group["name"], "site": site, "scaffold": scaffold,
                    "category": category, "options": variants, "parent_atoms": drawn.GetNumHeavyAtoms(),
                }))
            site_candidates.sort(key=candidate_rank)
            independent = disjoint_candidates(site_candidates, limit=5)
            alternatives = [item for item in site_candidates if item not in independent]
            candidates.extend((independent + alternatives)[:5])
    candidates.sort(key=candidate_rank)
    independent = disjoint_candidates(candidates, limit=MAX_CANDIDATES)
    alternatives = [item for item in candidates if item not in independent]
    ranked = (independent + alternatives)[:MAX_CANDIDATES]
    return [{**item, "id": f"U{index}"} for index, item in enumerate(ranked, 1)]


def candidate_rank(item):
    return (-len(item["options"]), len(item["variables"]), -item["parent_atoms"],
            item["group"], item["site"], item["scaffold"])


def definition_fragments(item):
    return {fragment["smiles"] for option in item["options"] for fragment in option["fragments"]}


def disjoint_candidates(candidates, *, limit, selected=()):
    covered = defaultdict(set)
    accepted = []
    for item in (*selected, *candidates):
        key = item["group"], item["site"]
        fragments = definition_fragments(item)
        if fragments & covered[key]:
            continue
        covered[key].update(fragments)
        accepted.append(item)
        if len(accepted) == limit:
            break
    return accepted


def label_definitions(definitions, *, groups=()):
    reserved = {label for group in groups for label in core_site_labels(group["core"]).values()}
    reserved.update(name for group in groups for item in group.get("sub_definitions", ())
                    for name in item.get("variables", ()))
    result = []
    for candidate in definitions:
        item = named_definition(candidate, reserved=reserved)
        reserved.update(item["variables"])
        result.append(item)
    return result


def select_definitions(candidates, choices, case_ids, support_ids, *, original_ids, claim_reasons=None,
                       paired_case_ids=()):
    by_id = {item["id"]: item for item in candidates}
    result = []
    for choice in choices:
        candidate = by_id.get(choice.candidate_id)
        if not candidate or not set(choice.case_ids) <= case_ids or not set(choice.support_ids) <= support_ids:
            continue
        cited_case_ids = choice.case_ids
        reason = choice.reason
        cited_id_set = set(cited_case_ids)
        if claim_reasons and cited_id_set.intersection(paired_case_ids):
            pair = next((pair for pair in claim_reasons if set(pair) <= cited_id_set), None)
            if pair is None:
                continue
            cited_case_ids = list(pair)
            reason = claim_reasons[pair]
            if not choice.support_ids:
                fragments = definition_fragments(candidate)
                candidate = next((item for item in candidates if item["group"] == candidate["group"]
                                  and item["site"] == candidate["site"]
                                  and len(item["variables"]) < len(candidate["variables"])
                                  and definition_fragments(item) == fragments), candidate)
        category = candidate["category"]
        upper_carbons = (choice.category_max if category and choice.support_ids
                         and choice.category_max >= category["carbons"] else 0)
        range_needs_source_check = bool(upper_carbons and not set(cited_case_ids + choice.support_ids) <= original_ids)
        result.append({**candidate, "case_ids": cited_case_ids, "support_ids": choice.support_ids,
                       "reason": reason,
                       "range_source_warning": RANGE_SOURCE_REVIEW if range_needs_source_check else "",
                       "category_max": 0 if range_needs_source_check else upper_carbons})
    return disjoint_candidates(result, limit=MAX_DEFINITIONS)


def complete_definitions(candidates, selected, *, groups=()):
    remaining = [{**candidate, "case_ids": [], "support_ids": [], "category_max": 0,
                  "reason": "按本案已观察片段的共同骨架及取代位置归纳。"} for candidate in candidates]
    return label_definitions(disjoint_candidates(remaining, limit=MAX_DEFINITIONS, selected=selected), groups=groups)


CASE_PATTERNS = (
    (8, re.compile(r"(?<![A-Za-z0-9])R\s*\d+\s*[a-z](?![A-Za-z0-9])|R\s*[a-z]\s*\d*\s*(?:选自|is\b)", re.I)),
    (5, re.compile(r"任选(?:地)?(?:被|经|含)|optionally\s+substituted", re.I)),
    (3, re.compile(r"选自|selected\s+from", re.I)),
    (2, re.compile(r"一些实施方案|(?:certain|some)\s+embodiments", re.I)),
    (2, re.compile(r"式[（(]|如下(?:式|所示)|(?:groups?|structures?)\s+(?:shown|depicted)|formula\s*\(", re.I)),
)
CLAIM_SUBSTITUENT_LIMIT = re.compile(
    r"(?<![A-Za-z0-9])(?P<site>R\s*(?:\d+[a-z]?|[a-z]\d*)?)\s*"
    r"(?:为|选自|=|is\b|are\b|represents?\b|selected\s+from\b)", re.I,
)
CLAIM_LABEL = re.compile(r"权利要求\s*(\d{1,3})")
CARBON_RANGE = re.compile(r"\bC\s*(\d+)\s*-\s*(\d+)\s*(?=[A-Za-z])", re.I)
DIRECT_PARENT_CLAIM = re.compile(
    r"^(?:(?:claim\s*|权利要求\s*)?\d{1,3}\s*[.、:]?\s*)?"
    r"(?:(?:根据|如)?权利要求|(?:(?:a|an|the)\s*)?compound(?:\s+for\s+use)?\s*"
    r"(?:according\s*to|of|to|in\s+accordance\s+(?:with|to)|as\s+claimed\s+in)\s*claims?\s*)"
    r"(\d{1,3})(?!\d|\s*(?:[-~至、,]|or\b|and\b|或|和)\s*\d)", re.I,
)
FAMILY_PATTERNS = {
    "烷基": re.compile(r"烷基|\balkyl\b", re.I),
    "烷氧基": re.compile(r"烷氧基|\balkoxy\b", re.I),
    "芳基": re.compile(r"芳(?:香)?基|\baryl\b", re.I),
    "杂芳基": re.compile(r"杂芳基|\bheteroaryl\b", re.I),
    "杂环基": re.compile(r"杂环(?:烷)?基|\bheterocycl\w*", re.I),
    "环烷基": re.compile(r"环烷基|\bcycloalkyl\b", re.I),
}
IMAGE_TEXT_SOURCES = {"page_image", "embedded_ocr"}
IMAGE_REVIEW_SOURCES = IMAGE_TEXT_SOURCES | {"ocr"}


def candidate_families(candidates):
    families = set()
    for candidate in candidates:
        if candidate["category"]:
            families.add(candidate["category"]["name"])
        scaffold = molecule(candidate["scaffold"])
        for ring in scaffold.GetRingInfo().AtomRings():
            atoms = [scaffold.GetAtomWithIdx(i) for i in ring]
            hetero = any(atom.GetAtomicNum() != 6 for atom in atoms)
            if all(atom.GetIsAromatic() for atom in atoms):
                families.add("杂芳基" if hetero else "芳基")
            else:
                families.add("杂环基" if hetero else "环烷基")
    return [FAMILY_PATTERNS[family] for family in sorted(families)]


def upper_case_ids(db, project, approved_hash=None, *, candidates=()):
    rows = db.execute("""SELECT e.id,e.document_id,e.page,e.section,e.excerpt,e.text_source,
                                json_extract(j.result,'$.figure_pages') AS figure_pages
                         FROM evidence e JOIN documents d ON d.id=e.document_id
                         JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
                         JOIN jobs j ON j.project_id=d.project_id AND j.request_key='pdf:'||d.id
                         WHERE d.kind='case' AND d.status='ready' AND e.superseded=0
                           AND (d.project_id=:project OR d.shared=1)
                           AND (:approved_hash IS NULL OR d.sha256=:approved_hash)
                           AND j.status='done' AND json_extract(j.result,'$.parser_version')=:parser
                           AND e.text_source IN ('pdf','ocr','llm_ocr','page_image','embedded_ocr')
                         ORDER BY (d.project_id=:project) DESC,d.created DESC,e.page,e.rowid
                         LIMIT 3000""", {"project": project, "approved_hash": approved_hash,
                                         "parser": PDF_TEXT_VERSION}).fetchall()
    family_patterns = candidate_families(candidates)
    page_rows, figures, structural_claim_pages = {}, {}, set()
    for row in rows:
        document = row["document_id"]
        if document not in figures:
            figures[document] = set(decode(row["figure_pages"]) if row["figure_pages"] else ())
        text = CARBON_RANGE.sub(r"C\1-\2 ", normal_text(row["excerpt"]))
        key = document, row["page"]
        structural_claim = row["section"] == "claim" and CLAIM_SUBSTITUENT_LIMIT.search(text)
        score = sum(weight for weight, pattern in CASE_PATTERNS if pattern.search(text))
        if score or structural_claim:
            score += 3 * sum(bool(pattern.search(text)) for pattern in family_patterns)
        if structural_claim:
            score += 4
            structural_claim_pages.add(key)
        rank = (row["text_source"] in IMAGE_TEXT_SOURCES, -score,
                row["page"] not in figures[document], row["section"] != "claim")
        if key not in page_rows or rank < page_rows[key][0]:
            page_rows[key] = rank, row["id"]

    ordered = sorted(page_rows, key=lambda key: page_rows[key][0])
    text_pages = [key for key in ordered if not page_rows[key][0][0]]
    selected, per_document = [], defaultdict(int)
    for key in text_pages:
        if per_document[key[0]] < 2:
            selected.append(key)
            per_document[key[0]] += 1
        if len(selected) == 4:
            break
    selected.extend([key for key in text_pages if key not in selected][:4 - len(selected)])
    if structural_claim_pages.isdisjoint(selected):
        best_claim = next((key for key in text_pages if key in structural_claim_pages), None)
        if best_claim:
            selected = selected[:1] + [best_claim] + selected[1:3]
    for document, page in tuple(selected):
        neighbors = [(document, page + delta) for delta in (1, -1)]
        neighbors = [key for key in neighbors if key in page_rows and key not in selected
                     and (key[1] in figures[document] or page_rows[key][0][1] <= -3)]
        if neighbors:
            selected.append(min(neighbors, key=lambda key: (key[1] not in figures[document], page_rows[key][0])))
        if len(selected) >= 7:
            break
    figure_pages = [key for key in ordered if key not in selected and
                    (key[1] in figures[key[0]] or page_rows[key][0][0])]
    if not selected:
        primary_figures = list(dict.fromkeys(key[0] for key in figure_pages))[:3]
        selected = [next(key for key in figure_pages if key[0] == document) for document in primary_figures]
        selected.extend([key for key in figure_pages if key not in selected][:3 - len(selected)])
        return [page_rows[key][1] for key in selected]
    if figure_pages:
        # Also retain a figure whose page may have no searchable text.
        selected.append(min(figure_pages, key=lambda key: (
            not page_rows[key][0][0], key[1] not in figures[key[0]], page_rows[key][0][1:])))
    return [page_rows[key][1] for key in selected]


def case_claim_links(db, references):
    """Keep a few direct compound-claim pairs touching the selected pages."""
    selected_pages = defaultdict(set)
    for ref in references:
        selected_pages[ref["document_id"]].add(ref["page"])
    links = defaultdict(list)
    for document, pages in selected_pages.items():
        rows = db.execute("""SELECT id,page,label,excerpt FROM evidence WHERE document_id=?
                             AND section='claim' AND superseded=0 AND text_source IN ('pdf','ocr','llm_ocr','embedded_ocr')
                             ORDER BY page,rowid""", (document,))
        claims = {}
        for row in rows:
            label = CLAIM_LABEL.fullmatch(row["label"])
            if not label:
                continue
            text = normal_text(row["excerpt"])
            parent = DIRECT_PARENT_CLAIM.match(text)
            values = {match["site"].strip().upper(): len(re.split(r"[.;]", text[match.end():], maxsplit=1)[0].strip())
                      for match in CLAIM_SUBSTITUENT_LIMIT.finditer(text)}
            claims.setdefault(int(label[1]), (row, values, int(parent[1]) if parent else None))
        for number, (child, child_values, parent_number) in claims.items():
            if parent_number is None or parent_number >= number or parent_number not in claims:
                continue
            parent, parent_values, _ = claims[parent_number]
            shared_sites = parent_values.keys() & child_values.keys()
            if not shared_sites or not ({parent["page"], child["page"]} & pages):
                continue
            anchor = child["page"] if child["page"] in pages else parent["page"]
            # Prefer explicit shorter choices at a shared site without treating length as a coverage test.
            reduction = max(parent_values[site] - child_values[site] for site in shared_sites)
            links[(document, anchor)].append((-reduction, number, parent["id"], child["id"]))

    selected = []
    for key in dict.fromkeys((ref["document_id"], ref["page"]) for ref in references):
        selected.extend({"parent_id": parent, "child_id": child}
                        for _, _, parent, child in sorted(links[key])[:2])
    return selected[:6]


def case_image_pages(db, references, *, priority_ids=()):
    by_document = {}
    for ref in references:
        document = ref["document_id"]
        if document not in by_document:
            job = db.execute("SELECT result FROM jobs WHERE kind='pdf' AND target=? AND status='done'",
                             (document,)).fetchone()
            by_document[document] = set((decode(job["result"]) if job else {}).get("figure_pages", ()))
    pages = [ref for ref in references if ref["page"] in by_document[ref["document_id"]]
             or ref["text_source"] in IMAGE_REVIEW_SOURCES
             or "[结构式]" in (ref.get("excerpt") or "")]
    supplements = pages[1:]
    supplements.sort(key=lambda ref: (ref["text_source"] not in IMAGE_TEXT_SOURCES,
                                      ref["text_source"] != "ocr"))
    ordered = [ref for ref in pages if ref["id"] in priority_ids] + pages[:1] + supplements
    unique = {}
    for ref in ordered:
        unique.setdefault((ref["document_id"], ref["page"]), ref)
    return list(unique.values())[:3]


def case_images(store, pages, *, expected=None):
    images = []
    by_document = defaultdict(list)
    for ref in pages:
        by_document[ref["document_id"]].append(ref)
    for document, refs in by_document.items():
        # Render the verified bytes, never a path that can be replaced between
        # validation and opening it in the renderer.
        try:
            data = store.original(document).read_bytes()
        except OSError:
            raise ReviewConflict("案例原件不可用，请重新确认。") from None
        if expected is not None and expected.get(document) != digest(data):
            raise ReviewConflict("案例原件已变更，请重新确认。")
        with TemporaryDirectory(prefix="markush-case-") as folder:
            source = Path(folder) / "case.pdf"
            source.write_bytes(data)
            pictures = render_pages(source, [ref["page"] for ref in refs])
        images.extend({"label": f"参考证据 {ref['id']} · 原件第 {ref['page']} 页",
                       "case_id": ref["id"], "data": pictures[ref["page"]]}
                      for ref in refs if ref["page"] in pictures)
    return images
