"""Prove full graph and port correspondence before transferring human choices."""
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass

from rdkit import Chem

from markush.chemistry import (ATOM_VARIABLE, ELEMENT_VALUES, LINKED_R_VALUE, atom_variable_count,
                        atom_variable_positions, chain_length_sites, core_site_labels,
                        draft_attachment_atoms, labels, linked_r_layout, molecule, rebuild, validate_core_components)
from markush.contracts import SubDefinition
from markush.substituents.fragments.split import (site_fragments_in_group, named_sub_definition, sub_definition_sources,
                             merge_split_sources, sub_definition_status, sub_variable_name)
from markush.revisions.mutations import combo_key, remap_ports, term_key
from markush.chem.term_semantics import absent_site


def pair_groups(old_groups, new_groups):
    """A disappearing name may have changed. Require a one-to-one match of all row IDs."""
    paired = {name:old_groups[name] for name in new_groups.keys() & old_groups.keys()}
    old, new = defaultdict(list), defaultdict(list)
    for name in old_groups.keys() - new_groups.keys():
        old[frozenset(old_groups[name]["assignments"])].append(name)
    for name in new_groups.keys() - old_groups.keys():
        new[frozenset(new_groups[name]["assignments"])].append(name)
    for ids in old.keys() & new.keys():
        if ids and len(old[ids]) == len(new[ids]) == 1:
            paired[new[ids][0]] = old_groups[old[ids][0]]
    return paired


def _marked_graphs(group, allow_linked, fixed):
    """Each signature marks exactly one R position. Preserve real X atom maps and stereo."""
    mol = molecule(group["core"])
    if mol is None or mol.GetStereoGroups():
        return None
    validate_core_components(mol)
    atom_variable_positions(mol, atom_variable_count(group), atom_choices=group.get("atom_choices"))
    if not allow_linked:
        labels(mol, core=True)
    sites = draft_attachment_atoms(mol)
    if not fixed <= sites.keys():
        return None
    for number, atom in sites.items():
        if number not in fixed:
            atom.SetAtomMapNum(0)
    plain = Chem.MolToSmiles(mol, isomericSmiles=True)
    marked = {}
    marker = max(fixed, default=0) + 1
    for number, atom in sites.items():
        if number in fixed:
            continue
        atom.SetAtomMapNum(marker)
        key = Chem.MolToSmiles(mol, isomericSmiles=True)
        atom.SetAtomMapNum(0)
        if key in marked:
            return None  # Symmetry permits multiple destinations, even with a familiar label.
        marked[key] = number
    return plain, marked


def site_map(before, after, *, allow_linked=False, fixed=frozenset()):
    """Prove a unique stereo-preserving port map, optionally holding specified labels fixed."""
    if (atom_variable_count(before) != atom_variable_count(after)
            or before.get("atom_choices") != after.get("atom_choices")):
        return None
    try:
        before_chains = chain_length_sites(molecule(before["core"]))
        after_chains = chain_length_sites(molecule(after["core"]))
        # A pure length-site renumbering also needs an ordered port map. An
        # ordinary SMILES comparison alone would lose the CXSMILES bounds.
        linked = allow_linked or bool(before_chains and after_chains)
        left, right = _marked_graphs(before, linked, fixed), _marked_graphs(after, linked, fixed)
        if not left or not right or left[0] != right[0] or left[1].keys() != right[1].keys():
            return None
        mapping = {old: right[1][key] for key, old in left[1].items()}
        mapping.update({number: number for number in fixed})
        if {mapping[n]: bounds for n, bounds in before_chains.items()} != after_chains:
            return None
        # Finally prove the entire numbered graph, including stereocentres
        # involving more than one attachment, under this single permutation.
        relabeled = molecule(before["core"])
        for number, atom in draft_attachment_atoms(relabeled).items():
            atom.SetAtomMapNum(mapping[number])
        target = molecule(after["core"])
        if Chem.MolToSmiles(relabeled) != Chem.MolToSmiles(target):
            return None
        if linked and linked_r_layout(target):
            if not allow_linked and any(int(name[1:]) not in after_chains for name in linked_r_layout(target)):
                return None
            return _linked_mapping(mapping, molecule(before["core"]), target)
        return mapping
    except (ValueError, RuntimeError, OverflowError, KeyError):
        return None


@dataclass(frozen=True)
class LinkedMapping(Mapping):
    """R numbers and fragment endpoints are separate namespaces on a linked drawing."""
    sites: dict
    ports: dict

    def __iter__(self):
        return iter(self.sites)

    def __getitem__(self, key):
        return self.sites[key]

    def __len__(self):
        return len(self.sites)


def _linked_mapping(mapping, before, after):
    # Port numbers are assigned in bond traversal order, excluding all current
    # variable numbers. Compute the old layout *before* relabeling any R site.
    left, right = linked_r_layout(before), linked_r_layout(after)
    for number, atom in draft_attachment_atoms(before).items():
        atom.SetAtomMapNum(mapping[number])
    marker = max(a.GetAtomMapNum() for a in after.GetAtoms()) + 1

    def anchors(mol, layout, translate):
        result = {}
        for label, ends in layout.items():
            site = translate(int(label[1:]))
            for end in ends:
                if end["atom_index"] is None:
                    target = translate(int(end["target"][1:]))
                else:
                    # Each external end of a bridge must be distinguishable even
                    # when both scaffold atoms have the same element and degree.
                    atom = mol.GetAtomWithIdx(end["atom_index"])
                    original = atom.GetAtomMapNum()
                    atom.SetAtomMapNum(marker)
                    target = (original, Chem.MolToSmiles(mol, isomericSmiles=True))
                    atom.SetAtomMapNum(original)
                key = (site, target, end["bond_type"])
                if key in result:
                    return None
                result[key] = end["port"]
        return result

    old, new = anchors(before, left, mapping.__getitem__), anchors(after, right, int)
    if not old or not new or old.keys() != new.keys():
        return None
    ports = {port:new[key] for key, port in old.items()}
    if len(ports) != len(set(ports.values())) or any(ports[old[k]] != new[k] for k in old):
        return None
    # A linked fragment can also connect to an ordinary outer site.
    ports.update({n:m for n,m in mapping.items() if f"R{n}" not in left})
    return LinkedMapping(mapping, ports)


def remap_terms(parts, mapping):
    """Only a verified linked map authorizes rewriting internal ports and R owners."""
    if (not isinstance(mapping, (dict, LinkedMapping)) or any(type(k) is not int or k < 1 for pair in mapping.items() for k in pair)
            or len(set(mapping.values())) != len(mapping)):
        return None
    result, used, x_sites = [], set(), set()
    try:
        for part in parts:
            if match := ATOM_VARIABLE.fullmatch(part):
                if match[1].startswith("0") or match[1] in x_sites or match[2] not in ELEMENT_VALUES:
                    return None
                x_sites.add(match[1])
                result.append(part)
                continue
            if linked := LINKED_R_VALUE.fullmatch(part):
                owner = int(linked[1][1:])
                if not isinstance(mapping, LinkedMapping) or owner not in mapping or owner in used:
                    return None
                translated = remap_terms([linked[2]], mapping.ports)
                if not translated:
                    return None
                used.add(owner)
                result.append(f"R{mapping[owner]}={translated[0]}")
                continue
            if vacant := absent_site(part):
                if vacant not in mapping or vacant in used:
                    return None
                used.add(vacant)
                result.append(f"[*:{mapping[vacant]}]")
                continue
            mol = molecule(part)
            if mol is None or len(Chem.GetMolFrags(mol)) != 1 or mol.GetStereoGroups():
                return None
            labels(mol)
            ports = draft_attachment_atoms(mol)
            if not ports or used.intersection(ports) or not ports.keys() <= mapping.keys():
                return None
            used.update(ports)
            for number, atom in ports.items():
                atom.SetAtomMapNum(mapping[number])
            result.append(Chem.MolToSmiles(mol, isomericSmiles=True)
                          if any(mapping[n] != n for n in ports) else part)
    except (ValueError, RuntimeError, OverflowError):
        return None
    return result


@dataclass(frozen=True)
class TerminalExpansion:
    """One fixed terminal atom became an ordinary R. This is not a renumbering."""
    site: int
    fragment: str
    ports: dict

    def extend(self, parts):
        return [*remap_ports(parts, self.ports), self.fragment]


def terminal_expansion(before, after):
    """Prove one unique leaf replacement without changing an existing R.
    Do not use for locks, equivalent formulas or general scaffold alignment.
    """
    from .linked_graph import internal_connections

    if atom_variable_count(before) or atom_variable_count(after):
        return None
    try:
        old, new = molecule(before["core"]), molecule(after["core"])
        if not old or not new or old.GetNumAtoms()!=new.GetNumAtoms() or old.GetStereoGroups():
            return None
        source, target = draft_attachment_atoms(old), draft_attachment_atoms(new)
        if not source or not source.keys() < target.keys() or len(target)!=len(source)+1:
            return None
        site, = target.keys() - source.keys()
        added = target[site]
        if (added.GetDegree()!=1 or not added.GetNeighbors()[0].GetAtomicNum()
                or added.GetBonds()[0].GetBondType()!=Chem.BondType.SINGLE):
            return None
        if any(sum(p["atom_index"] is not None for p in ends)>1 for ends in linked_r_layout(old).values()):
            return None  # no claim of alignment between multiple scaffold ends
        target_smiles = Chem.MolToSmiles(new)
        found = None
        for atom in old.GetAtoms():
            if (atom.GetAtomicNum()<=1 or atom.GetDegree()!=1 or atom.GetAtomMapNum()
                    or atom.GetFormalCharge() or atom.GetNumRadicalElectrons() or atom.GetIsotope()
                    or not atom.GetNeighbors()[0].GetAtomicNum()
                    or atom.GetBonds()[0].GetBondType()!=Chem.BondType.SINGLE):
                continue
            masked = Chem.RWMol(old)
            masked.ReplaceAtom(atom.GetIdx(), Chem.Atom(added))
            if Chem.MolToSmiles(masked)!=target_smiles:
                continue
            if found is not None:
                return None
            found = atom, Chem.MolToSmiles(masked, canonical=False)
        if found is None:
            return None
        # Reordering the graph cannot by itself disambiguate symmetric ports.
        leaf, substituted = found
        mapping = site_map(dict(before, core=substituted), after, allow_linked=True)
        if not mapping or any(k!=v for k,v in mapping.items()):
            return None
        # Numbering an ordinary site can consume an internal join number.
        left, right = internal_connections(old), internal_connections(new)
        if left.keys()!=right.keys():
            return None
        ports = {v:right[k] for k,v in left.items() if v!=right[k]}
        piece = Chem.RWMol()
        piece.AddAtom(Chem.Atom(leaf))
        piece.AddAtom(Chem.Atom(added))
        piece.AddBond(0,1,Chem.BondType.SINGLE)
        Chem.SanitizeMol(piece)
        return TerminalExpansion(site,Chem.MolToSmiles(piece),ports)
    except (ValueError, RuntimeError, OverflowError):
        return None


def same_mapped_cut(old, new, mapping):
    """Compare the complete ordered port assignment under a proved graph map."""
    expected = remap_terms(old, mapping)
    return expected is not None and combo_key(expected) == combo_key(new)


def _same_products(before, after, mapping):
    """Check each row and each explicit combination without adding any new observations."""
    def product(group, values):
        return rebuild(group["core"], values, x_sites=atom_variable_count(group),
                       atom_choices=group.get("atom_choices"))

    if before["assignments"].keys() != after["assignments"].keys():
        return False
    for identifier, old in before["assignments"].items():
        new = after["assignments"][identifier]
        if not same_mapped_cut(old, new, mapping) or product(before, old) != product(after, new):
            return False
    old_limits, new_limits = before.get("combinations"), after.get("combinations")
    if old_limits is None or new_limits is None:
        return old_limits is new_limits
    # Under a proved whole-graph isomorphism, identical mapped terms for every port
    # also establish product identity for combinations not assigned to any input.
    remaining = Counter(combo_key(parts) for parts in new_limits)
    for parts in old_limits:
        expected = remap_terms(parts, mapping)
        if expected is None:
            return False
        remaining[combo_key(expected)] -= 1
    return not any(remaining.values())


def verified_relabeling(before, after):
    """A proof covers all rows and explicit combinations, not just the port numbers."""
    if before.get("partial_evidence") or after.get("partial_evidence"):
        return False
    mapping = site_map(before, after, allow_linked=True)
    if not mapping:
        return False
    try:
        return _same_products(before, after, mapping)
    except (ValueError, RuntimeError, OverflowError):
        return False


def _moved_options(old, new, original, updated, mapping):
    """Only root fragments use external site numbers. Template and nested ports are local."""
    options = merge_split_sources(old["options"], verify_ids=True)
    sources = {term_key(text): sorted(ids) for text, ids in original.items()}
    candidates = defaultdict(list)
    for text in updated:
        candidates[term_key(text)].append(text)
    for option in options:
        for fragment in option["fragments"]:
            text = fragment["smiles"]
            ids = sources.get(term_key(text))
            if ids is None or fragment["input_ids"] != ids:
                return None
            if sub_definition_status(old, option, text) != "verified":
                return None
            if not old.get("parent_id"):
                mapped = remap_terms([text], mapping)
                if not mapped:
                    return None
                text = mapped[0]
            matches = candidates[term_key(text)]
            if len(matches) != 1:
                return None
            target = fragment["smiles"] = matches[0]
            if sorted(updated[target]) != ids:
                return None
            if sub_definition_status(new, option, target) != "verified":
                return None
            fragment["input_ids"] = updated[target]
    return options


def _inherited(old, current):
    # A direct split stores a compact definition. Posting the same definition
    # through the complete form supplies defaults for every optional field.
    if old == current:
        return True
    return len(old) == len(current) and all(SubDefinition.model_validate(a) == SubDefinition.model_validate(b)
                                            for a, b in zip(old, current))


def migrate_definitions(before, after, mapping):
    """Atomically move a manual definition forest. On any uncertainty leave it untouched.

    Call after assignments and group limits have been translated, before pruning.
    The returned IDs identify proved transfers, never changes explicitly made in the form.
    """
    definitions = before.get("sub_definitions")
    if (not definitions or not mapping or not any(k != v for k, v in mapping.items())
            or before["name"] != after["name"]):
        return set()
    try:
        if (not _inherited(definitions, after.get("sub_definitions", ()))
                or site_map(before, after) != mapping or not _same_products(before, after, mapping)):
            return set()
        previous, migrated = {}, {}
        offsets = Counter()
        names = set(core_site_labels(after["core"]).values())
        names.update(f"X{i + 1}" for i in range(atom_variable_count(after)))
        used = set()
        for old in definitions:
            if (old.get("source", "manual") != "manual" or old.get("category") or old.get("category_max")
                    or old["group"] != before["name"] or old["id"] in previous):
                return set()
            site = mapping[old["site"]]
            if not 1 <= site <= 99:
                return set()
            parent, index = old.get("parent_id"), old.get("parent_index")
            if parent:
                if previous[parent]["site"] != old["site"]:
                    return set()
                original = sub_definition_sources(previous[parent], index)
                updated = sub_definition_sources(migrated[parent], index)
            else:
                original = site_fragments_in_group(before, old["site"])
                updated = site_fragments_in_group(after, site)
            options = _moved_options(old, {**old, "site": site}, original, updated, mapping)
            if not options:
                return set()
            for option in options:
                for fragment in option["fragments"]:
                    key = (site, parent, index, fragment["smiles"])
                    if key in used:
                        return set()
                    used.add(key)
            # Some historical definitions stored the chosen names without a
            # separate custom_variables list. Do not turn these into defaults.
            custom = old.get("custom_variables") or [
                name if name != sub_variable_name(old["site"], offsets[site] + i) else None
                for i, name in enumerate(old["variables"])
            ]
            candidate = named_sub_definition(
                after["name"], site, old["scaffold"], options, offset=offsets[site],
                definition_id=old["id"], display_mode=old.get("display_mode", "independent"),
                custom_variables=custom, parent_id=parent, parent_index=index)
            variables = candidate["variables"]
            if len(set(variables)) != len(variables) or names.intersection(variables):
                return set()
            names.update(variables)
            offsets[site] += len(variables)
            previous[old["id"]] = old
            migrated[old["id"]] = candidate
    except (ValueError, RuntimeError, KeyError, IndexError, TypeError, OverflowError):
        return set()
    after["sub_definitions"] = list(migrated.values())
    return set(migrated)
