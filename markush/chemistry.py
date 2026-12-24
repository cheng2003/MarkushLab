"""Public chemistry API and ordered proposal passes. Keep the existing import paths for clients."""
from .chem import decomposition as chem_decomposition
import csv
import io
import json
import logging
import re
import time
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations, count, product
from math import atan2, cos, hypot, pi, prod, sin
from markush.chem.term_semantics import (
    CH_SITE, CandidateSearchLimit, ChemicalExclusion, ReconstructionUncertain, absent_site,
    remove_vacant, validate_ch_sites,
)
from rdkit import Chem, rdBase
from rdkit.Chem import rdCoordGen, rdDepictor
from rdkit.Chem import rdFMCS, rdRGroupDecomposition as rgd
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Chem.Scaffolds import MurckoScaffold
from rdkit.Geometry import Point2D
from markush.chem.inputs import MAX_ROWS, MOLECULE_ID_HEADERS, molecule, identity, import_csv, validate_molecule_rows
from markush.chem.sites import (
    ATOM_VALUES, ELEMENT_VALUES, ATOM_VARIABLE, LINKED_R_VALUE, x1_atom, atom_variable_count,
    atom_variable_positions, is_atom_variable, set_x1_element, validate_core_components, labels,
    attachment_bond_types, FULLWIDTH_SMILES, RING_LABEL, CUSTOM_VAR_LABEL, CHAIN_LENGTH_LABEL,
    CUSTOM_SITE_AAM_OFFSET, ELEMENT_SYMBOLS, CUSTOM_BRACKET_VAR, CUSTOM_CX_LABEL, parse_chain_length_label,
    chain_length_sites, V3000_ATOM_LINE, custom_variable_label, site_display_name, core_site_labels,
    serialize_draft_mol, read_molfile_with_custom_labels, draft_smiles_molecule, normalize_markush_smiles,
    draft_attachment_atoms, validate_draft_site_names as _validate_draft_site_names,
    draft_formula_molfile_to_smiles, validated_formula_smiles,
)
from markush.chem.links import (
    linked_r_layout, linked_scaffold_notes, split_linked_r_values, linked_r_outer_bonds, DIRECT_BONDS,
    direct_bond_type, LinkedValueMismatch, validate_linked_r_values, cut_linked_r_sites,
    validate_draft_structure,
)
from markush.chem.rebuild import (
    rebuild, ASSIGNMENT_TERM, DIRECT_ASSIGNMENT_TERMS, zip_direct_fragments as _zip_direct_fragments,
    ChainDomainError, validate_chain_terms, rebuild_molecule,
)
from markush.chem.coverage import MAX_COMBINATIONS, coverage
from markush.chem.decomposition import (
    fold_constant_substituents, scaffold, instantiate_chain_sites as _instantiate_chain_sites,
)
from markush.chem.candidates import (
    MAX_CROSS_SERIES_TRIALS, MAX_ATOM_VARIABLE_TRIALS, MAX_BRANCH_TRIALS, MAX_REFINEMENT_SEEDS,
    MAX_BONDS_FOR_TWO_CUTS, MAX_BRIDGE_TRIALS, MAX_OPTIONAL_SITE_TRIALS, PROBE_ISOTOPES, DUMMY_ATOM,
    POLAR_ATOM, validate_candidates, fixed_candidates, retain_verified_partition, ring_atom_systems,
    ring_systems, mark_cut_sites, branch_cores, branch_signatures, branch_candidates, cross_series_candidates,
    probe_carbons, attachment_anchor_fragments, variable_anchors, atom_variable_candidates, bridge_cut_pairs,
    bridge_signatures, bridge_candidates, merge_bridges as _merge_bridges,
)
from markush.chem.refinement import (
    split_at_consistent_sites, optional_site_candidates, shortened_ring_cores,
    refine_weak_ring_groups, separate_verified_groups, add_variable_branch,
    keep_distinct_aryl_structures,
)
from markush.chem.depiction import (
    prepare_formula_layout, draft_figure_molfile_with_labels, draft_figure_molfile, format_svg_variable_label,
    draw_variable_labels, FRAGMENT_CUT_FRACTION, substituent_variable_label, prepare_substituent_depiction,
    fragment_endpoint_order, draw_substituent, ring_labels, ring_label_boxes,
    svg_ring_labels as _svg_ring_labels, svg_cached as _svg_cached, svg, svg_cache_info,
)


ABLATION_PASSES = ("optional_site_candidates", "refine_weak_ring_groups", "add_variable_branch", "keep_distinct_aryl_structures")
PROPOSAL_PASSES = ("bridge_candidates", *ABLATION_PASSES, "compact_verified_layouts", "absorb_fixed_structures")
log = logging.getLogger(__name__)


def decompose_chain_length_core(records, core_text, *, name="系列", selected_ids=None,
                                x_sites=0, atom_choices=None, max_trials=64, collect_choices=False):
    """Keep every verified allocation until the length search proves uniqueness."""
    return chem_decomposition.decompose_chain_length_core(
        records, core_text, name=name, selected_ids=selected_ids, x_sites=x_sites, atom_choices=atom_choices,
        max_trials=max_trials, collect_choices=collect_choices, join=rebuild,
    )


def decompose(records, core_text, name="系列", selected_ids=None, *, collect_choices=False, search=None):
    return chem_decomposition.decompose(records, core_text, name, selected_ids, collect_choices=collect_choices,
                                        join=rebuild, search=search)


def propose(records, *, passes=None, trace=None, progress=None):
    from markush.formulas.shared_layout import absorb_fixed_structures, compact_verified_layouts

    def report(text, completed):
        if progress:
            progress(text, completed=completed, total=12)

    enabled = set(PROPOSAL_PASSES if passes is None else passes)
    if enabled - set(PROPOSAL_PASSES):
        raise ValueError("候选归纳阶段名称无效。")
    valid = [row for row in records if not row["problems"]]
    report("整理输入结构与环系", 0)
    frameworks = {
        key: Chem.MolToSmiles(MurckoScaffold.GetScaffoldForMol(molecule(key)), isomericSmiles=False)
        for key in dict.fromkeys(row["key"] for row in valid)
    }
    report("提取共享母核与侧链", 1)
    candidates, branched = branch_candidates(valid, frameworks)
    series = defaultdict(list)
    for row in valid:
        if row["key"] not in branched:
            series[frameworks[row["key"]]].append(row)
    report("比较不同骨架系列", 2)
    cross_series, consumed = cross_series_candidates(series, len(candidates) + 1)
    candidates.extend(cross_series)
    remaining = [(core, rows) for core, rows in series.items() if core not in consumed]
    report("逐系列提取取代基并回拼", 3)
    for index, (series_core, rows) in enumerate(
            sorted(remaining, key=lambda item: len(item[1]), reverse=True), len(candidates) + 1):
        mols = [molecule(row["key"]) for row in rows]
        search_limited = False
        try:
            candidate_core, search_limited = scaffold(mols)
        except (ValueError, RuntimeError):
            candidate_core = None
        trials = [(candidate_core, "fixed_structure" if len(rows) == 1 else "common_substructure")]
        if len(rows) > 1 and series_core != candidate_core:
            trials.append((series_core, "series_scaffold"))
        core, method, result = None, None, None
        best_score = None
        exact_choices = []
        for trial_core, trial_method in trials:
            if not trial_core:
                continue
            try:
                trial = decompose(rows, trial_core, f"系列 {index}")
            except (ValueError, RuntimeError):
                continue
            verified = sum(len(group["assignments"]) for group in trial["groups"])
            score = verified, -len(trial["groups"])
            if best_score is None or score > best_score:
                core, method, result, best_score = trial_core, trial_method, trial, score
            if (len(trials) > 1 and verified == len(rows) and len(trial["groups"]) == 1 and
                    coverage(rows, trial["groups"])["exact"]):
                mapped_core = trial["groups"][0]["core"]
                exact_choices.append((identity(molecule(mapped_core)), trial_method, trial))
        if result is None:
            reason = "公共骨架搜索达到时限，需指定骨架或拆分。" if search_limited else "需要人工指定骨架或拆分。"
            result = {"groups": [], "pending": [{"id": row["id"], "reason": reason} for row in rows]}
        alternatives = []
        if len(exact_choices) == 2 and exact_choices[0][0] != exact_choices[1][0]:
            _, alternative_method, alternative = exact_choices[1]
            alternatives.append({"id": f"C{index}-B", "core": alternative["groups"][0]["core"],
                                 "method": alternative_method, **alternative})
        candidates.append({"id": f"C{index}", "core": core, "input_ids": [row["id"] for row in rows],
                           "method": method, "search_limited": search_limited,
                           "alternatives": alternatives, **result})
    candidates = separate_verified_groups(candidates)
    for site_count in (1, 2):
        report(f"核对环上 {site_count} 个原子变量", 3 + site_count)
        candidates = atom_variable_candidates(valid, candidates, site_count)
    baseline = candidates
    if trace:
        trace("baseline", candidates)
    stages = (bridge_candidates, optional_site_candidates, refine_weak_ring_groups,
              add_variable_branch, keep_distinct_aryl_structures)
    titles = ("核对桥接片段", "核对可选取代位置", "细化共同骨架", "核对侧链变量", "核对芳环连接方式")
    for index, (stage, run_pass, title) in enumerate(zip(PROPOSAL_PASSES[:len(stages)], stages, titles, strict=True), 6):
        if stage in enabled:
            report(title, index)
            candidates = run_pass(valid, candidates)
            if trace:
                trace(stage, candidates)
    if "compact_verified_layouts" in enabled:
        report("核对共用连接位与桥接组合", 11)
        candidates = compact_verified_layouts(valid, candidates, frameworks)
        if trace:
            trace("compact_verified_layouts", candidates)
    report("校验全部编号与已列组合", 11)
    if any(item["pending"] and item["groups"] for item in candidates):
        candidates = retain_verified_partition(valid, candidates)
    try:
        validate_candidates(records, candidates)
    except ValueError as exc:
        log.warning("候选校验失败，回退到经过核验的分组。%s", exc)
        try:
            validate_candidates(records, baseline)
            candidates, fallback = baseline, "baseline"
        except ValueError:
            candidates, fallback = fixed_candidates(valid), "fixed_structures"
            validate_candidates(records, candidates)
        if candidates:
            candidates = [{**candidates[0], "validation_fallback": fallback}, *candidates[1:]]
        if trace:
            trace(f"fallback:{fallback}", candidates)
    if "absorb_fixed_structures" in enabled and all(len(candidate["groups"]) == 1 for candidate in candidates):
        groups = [candidate["groups"][0] for candidate in candidates]
        absorbed = absorb_fixed_structures(valid, groups)
        if absorbed is not groups:
            by_name = {group["name"]: group for group in absorbed}
            updated = []
            for candidate, group in zip(candidates, groups, strict=True):
                merged = by_name.get(group["name"])
                if merged is group:
                    updated.append(candidate)
                elif merged is not None:
                    updated.append({**candidate, "core": merged["core"], "input_ids": list(merged["assignments"]),
                                    "groups": [merged], "method": "absorbed_fixed_structures", "alternatives": []})
            try:
                validate_candidates(records, updated)
            except ValueError:
                log.warning("固定结构归并未通过整批核验，保留原分组。")
            else:
                candidates = updated
                if trace:
                    trace("absorb_fixed_structures", candidates)
    return candidates
