"""Finite terms, attachment domains and explicit clause restrictions for Stage 1."""
from collections import defaultdict
from itertools import product
from math import prod

from rdkit import Chem

from markush.chemistry import (ATOM_VARIABLE, LINKED_R_VALUE, atom_variable_count, labels, linked_r_layout,
                        linked_r_outer_bonds, molecule, rebuild)
from markush.chem.term_semantics import ChemicalExclusion, absent_site, vacant_endpoint


def scope_slots(definition, additional=()):
    core = molecule(definition["core"])
    if core is None:
        raise ValueError("通式骨架无法解析。")
    layout = linked_r_layout(core)
    outer = linked_r_outer_bonds(core, layout)
    required = {*layout, *(f"R{number}" for number in outer),
                *(f"X{number}" for number in range(1, definition["x_sites"] + 1))}
    options = {}
    for term in (*definition["terms"], *additional):
        if atom := ATOM_VARIABLE.fullmatch(term):
            slots = {f"X{atom[1]}"}
        elif number := absent_site(term):
            vacant_endpoint(core, number, definition.get("atom_choices"))
            slots = {f"R{number}"}
        else:
            linked = LINKED_R_VALUE.fullmatch(term)
            fragment = molecule(linked[2] if linked else term)
            if fragment is None:
                raise ValueError("成文取代基无法解析。")
            ports = labels(fragment)
            slots = ({linked[1], *(f"R{port}" for port in ports if port in outer)} if linked
                     else {f"R{port}" for port in ports})
        if not slots or not slots <= required:
            raise ValueError("成文取值与通式连接位不一致。")
        options[term] = frozenset(slots)
    if set().union(*options.values()) != required:
        raise ValueError("成文未列齐通式的所有取值位置。")
    return frozenset(required), options


def has_all_slots(parts, required, options):
    unused = required
    for term in parts:
        slots = options.get(term)
        if slots is None or not slots <= unused:
            return False
        unused = unused - slots
    return not unused


def inherited_restrictions(claims):
    """Claims may narrow a parent's combinations or inherit them unchanged."""
    result = {}
    for claim in claims:
        result[claim["id"]] = (result.get(claim.get("parent"), set()) | set(claim.get("combinations", {})))
    return result


def _is_rectangle(rows, required, options):
    # Product cardinality is sufficient only for a single disjoint partition.
    # Different bridge topologies must retain the explicit rows.
    domains = defaultdict(set)
    for value, slots in options.items():
        domains[slots].add(value)
    return (sum(map(len, domains)) == len(required)
            and all(has_all_slots(row, required, options) for row in rows)
            and prod(len(values) for values in domains.values()) == len(set(rows)))


MAX_APPLICABILITY_TRIALS = 512


class ApplicabilityLimit(Exception):
    """Only necessary conditions can be proved for this domain."""


def vacancy_requirements(group, terms):
    """Map each optional R to its actual X neighbour, or None for a fixed N."""
    core = molecule(group["core"])
    anchors = {}
    for number in sorted({site for term in terms if (site := absent_site(term))}):
        port = vacant_endpoint(core, number, group.get("atom_choices"))
        atom = port.GetNeighbors()[0]
        anchors[number] = atom.GetAtomMapNum() or None
    return anchors


def _pendant(slots, values):
    """A branch on one single bond cannot close a ring or change a core bond order."""
    if len(slots) != 1 or not next(iter(slots)).startswith("R"):
        return False
    for value in values:
        if LINKED_R_VALUE.fullmatch(value) or absent_site(value):
            return False
        mol = molecule(value)
        if not mol or len(Chem.GetMolFrags(mol)) != 1:
            return False
        ports = [atom for atom in mol.GetAtoms() if not atom.GetAtomicNum()]
        if len(ports) != 1 or ports[0].GetDegree() != 1:
            return False
        bond = ports[0].GetBonds()[0]
        if bond.GetBondType() != Chem.BondType.SINGLE or bond.GetIsAromatic():
            return False
    return True


def _local_conditions(group, rows, options):
    """Project provably feasible combinations, never the correlations in the input CSV.

    Even on a fixed aromatic nitrogen, a remote X can affect ring valence.
    Enumerate only small, disjoint domains and remove every independent column.
    """
    columns = defaultdict(list)
    optional = set()
    for term, slots in options.items():
        if absent_site(term):
            optional.add(slots)
        columns[slots].append(term)
    if not any(len(columns[slots]) > 1 for slots in optional):
        return
    unsupported = "缺省位置的适用条件未能完整核对，请核对芳香环、原子选项和连接方式。"
    if sum(map(len, columns)) != len(set().union(*columns)):
        raise ApplicabilityLimit("桥接片段可能占用多个位置，缺省条件的全部搭配仍需核对。")

    # Only the condition is projected. The scope pass still examines full
    # products, including these branches, under its own shared budget.
    anchors = []
    if prod(map(len, columns.values())) > MAX_APPLICABILITY_TRIALS:
        for slots in list(columns):
            if slots not in optional and _pendant(slots, columns[slots]):
                anchors.append(next(t for t in rows[0] if options[t] == slots))
                del columns[slots]
    if prod(map(len, columns.values())) > MAX_APPLICABILITY_TRIALS:
        raise ApplicabilityLimit("缺省位置的适用条件超过核算上限，尚未核完全部搭配。")
    valid = set()
    for values in product(*columns.values()):
        try:
            rebuild(group["core"], (*anchors, *values), x_sites=atom_variable_count(group),
                    atom_choices=group.get("atom_choices"))
        except ChemicalExclusion:
            continue
        except (ValueError, RuntimeError) as error:
            # A failed trial cannot justify dropping a combination from the
            # text. Emit only the necessary conditions and keep review open.
            raise ApplicabilityLimit("核算缺省条件时发生回拼异常，尚未核完全部适用条件。") from error
        valid.add(frozenset(values))
    if not valid or any(frozenset(t for t in row if options[t] in columns) not in valid for row in rows):
        raise ValueError(unsupported)
    remaining = set(columns)
    for slots, values in columns.items():
        domain = set(values)
        projected = {row - domain for row in valid}
        if len(projected) * len(domain) == len(valid):
            valid = projected
            remaining.remove(slots)
    if not remaining:
        return
    if not (remaining & optional) or any(len(slots) != 1 for slots in remaining):
        raise ValueError(unsupported)
    yield sorted(tuple(sorted(row)) for row in valid)


def clause_limits(group, rows, *, explicit, write_all):
    """Return whole-row limits or independent local applicability conditions."""
    if not rows:
        return False, []
    if write_all:
        return True, []
    terms = {part for row in rows for part in row}
    if not explicit and not any(absent_site(t) for t in terms):
        return False, []
    definition = {**group, "x_sites": atom_variable_count(group), "terms": terms}
    required, options = scope_slots(definition)
    if explicit and not _is_rectangle(rows, required, options):
        return True, []
    if not all(has_all_slots(row, required, options) for row in rows):
        raise ValueError("无法确定每组取值适用的连接位置。")
    return False, list(_local_conditions(group, rows, options))
