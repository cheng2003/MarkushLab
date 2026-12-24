"""Synthetic Ketcher ring ports, aromatic writer stability and X substitution."""
import re

import pytest
from rdkit import Chem

from markush.chemistry import (core_site_labels, draft_formula_molfile_to_smiles, import_csv,
                              molecule, normalize_markush_smiles, rebuild, split_linked_r_values)
from markush.chem_sites import (_verify_drawn_connections, read_molfile_with_custom_labels,
                                validated_formula_smiles)
from markush.stage1_candidates import concrete_variants, solve_rows, split_concrete
from markush.term_semantics import ReconstructionUncertain

RING = 'FC1=C(Cl)[*:27]=C(Br)[*:7]=C1'
MIXED = 'FC1=C(Cl)[CH:2]=C(Br)[*:7]=[CH:1]1'
CHOICES = {'X1':['CH'], 'X2':['CH','N']}


def block(smiles, label='R27'):
    """V3000 R# for native R groups and a quoted alias for a custom site."""
    def stamp(m):
        site = int(m[3])
        name = label if site == 27 else 'R' + str(site)
        if name.startswith('R') and int(name[1:]) <= 32:
            return m[1]+'R#'+m[2]+'0 RGROUPS=(1 '+name[1:]+')'
        return m[1]+'"'+name+'"'+m[2]+'0'

    source = Chem.MolToMolBlock(molecule(smiles),forceV3000=True)
    return re.sub(r'^(M  V30 \d+ )R( [^\n]+? )(\d+)(?: VAL=\S+)?$',stamp,source,flags=re.M)


def inputs(*targets):
    csv = 'id,smiles\n'+''.join(f'{i},{v}\n' for i,v in enumerate(targets))
    return import_csv(csv.encode(),retain_unspecified=True)


@pytest.mark.parametrize('name',['R27','R2','R32','X2','L1'])
def test_ring_stays_aromatic_after_canvas_and_repeated_normalization(name):
    molfile = block(RING,name)
    assert 'RGROUPS=(1 7)' in molfile
    core = draft_formula_molfile_to_smiles(molfile)
    for _ in range(3):
        mol = molecule(core)
        assert set(core_site_labels(mol).values()) == {'R7',name}
        assert sum(b.GetIsAromatic() for b in mol.GetBonds()) == 6
        assert normalize_markush_smiles(core) == core
        core = validated_formula_smiles(mol)
    rows = inputs('Fc1c(Cl)cc(Br)cc1','Fc1c(Cl)nc(Br)cc1','Fc1c(Cl)cc(Br)nc1','Fc1c(Cl)cc(I)cc1')
    auto,pending = solve_rows(dict(core=core),rows)
    assert set(auto)=={'0','1','2'} and set(pending)=={'3'}
    for key,parts in auto.items():
        assert rebuild(core,parts)==rows[int(key)]['key']
        linked,_ = split_linked_r_values(parts)
        site = next(k for k in linked if k != 'R7')
        assert ('N' in linked[site]) == (key=='1')
        assert ('N' in linked['R7']) == (key=='2')


def test_x_and_ring_fragment_stay_at_their_own_anchors():
    core = draft_formula_molfile_to_smiles(block(MIXED))
    group = dict(core=core,x_sites=2,atom_choices=CHOICES)
    rows = inputs('Fc1c(Cl)cc(Br)cc1','Fc1c(Cl)nc(Br)cc1','Fc1c(Cl)nc(Br)nc1','Fc1c(Cl)cc(I)cc1')
    auto, pending = solve_rows(group,rows)
    assert set(auto)=={'0','1','2'} and set(pending)=={'3'}
    for key,terms in auto.items():
        assert 'X1=CH' in terms and ('X2=CH' if key=='0' else 'X2=N') in terms
        assert ('N' in split_linked_r_values(terms)[0]['R7']) == (key=='2')
        assert rebuild(core,terms,x_sites=2,atom_choices=CHOICES)==rows[int(key)]['key']
    concrete,variables,absent = next(concrete_variants(group,[('CH','N')]))
    with pytest.raises(ReconstructionUncertain):
        split_concrete(group,rows,concrete.replace('Cl','I'),variables,absent)


def test_ring_and_vacant_ordinary_site_on_another_ring():
    core = draft_formula_molfile_to_smiles(block('FC1=C(Cl)[*:27]=C(c2[c:1]([*:8])cccc2)[*:7]=C1'))
    choices = {'X1':['C','N']}
    rows = inputs('Fc1c(Cl)cc(-c2ncccc2)cc1', 'Fc1c(Cl)cc(-c2c(C)cccc2)cc1')
    auto,pending = solve_rows(dict(core=core,x_sites=1,atom_choices=choices),rows)
    assert not pending and set(auto)=={'0','1'}
    for key,terms in auto.items():
        assert ('[*:8]' in terms) == (key=='0')
        assert rebuild(core,terms,x_sites=1,atom_choices=choices)==rows[int(key)]['key']


def test_ring_renumbering_does_not_accept_a_broken_bond_or_moved_label():
    mol = read_molfile_with_custom_labels(block(RING))
    text = validated_formula_smiles(mol)
    for bad in (text.replace('27','28'), Chem.MolToSmiles(mol)):
        with pytest.raises(ValueError,match='连接|键型'):
            _verify_drawn_connections(mol,bad)
