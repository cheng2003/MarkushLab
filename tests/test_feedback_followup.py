"""Post-deployment review scenarios. Only local, synthetic graphs."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from rdkit import Chem

from markush.chemistry import import_csv, normalize_markush_smiles, molecule
from markush.stage1_drawing import catalog
from test_workspace_v2 import lab, post, upload, wait
from test_workspace_review import apply, save_first
from test_feedback_1222 import CORE, SERIES


def make_rows(smiles):
    return 'ID,SMILES\n'+''.join(f'{i:03d},{s}\n' for i,s in enumerate(smiles,1))


def test_mixed_bridge_atom_and_two_free_ends():
    core = normalize_markush_smiles('Fc1[n:1]c(Cl)ccc1C([*:4])([*:5])C1CC[*:13]CC1')
    formula = dict(core=core, x_sites=1, atom_choices={'X1':['CH','N']})
    combos = [(a,b,c) for a in 'nc' for b in ['C(C)','C(CC)(C)','C1(CC1)','C1(COCC1)'] for c in 'OSN']
    data = make_rows([f'Fc1{a}c(Cl)ccc1{b}C1CC{c}CC1' for a,b,c in combos])
    records = import_csv(data.encode(), retain_unspecified=True)
    payload = dict(formula=formula, records=records, protected=[], history={})
    saved = catalog(payload)
    assert len(saved['auto']) == 24
    assert saved['auto'] == catalog(dict(payload, records=records[::-1]))['auto']
    assert '001' not in catalog(dict(payload, protected=['001']))['auto']
    for ix,(a,b,c) in enumerate(combos,1):
        parts = saved['auto'][f'{ix:03d}']
        assert ('X1=N' if a=='n' else 'X1=CH') in parts
        assert any(t.startswith('R13='+c+'(') for t in parts)
        if b=='C(C)':
            assert '[H][*:4]' in parts and 'C[*:5]' in parts
        elif b=='C(CC)(C)':
            assert 'C[*:4]' in parts and 'CC[*:5]' in parts
        else:
            figure = molecule(next(saved['rings'][t]['figure'] for t in parts if t in saved['rings']))
            assert len(figure.GetRingInfo().AtomRings()[0]) == (3 if b=='C1(CC1)' else 5)


def append_drawing(client,root,batch,core,prior=None):
    path = root+'/batches/'+batch+'/drawing'
    task = post(client,path,json=dict(core=core, expected_head=prior))
    wait(client,root+'/jobs/'+task['job_id'])
    plan = post(client,path+'/preview',json=dict(job_id=task['job_id'],expected_head=prior))
    return post(client,path+'/apply',json=dict(expected_head=prior,preview_id=plan['preview_id'],confirmed=True))['revision_id']


def test_retaining_old_matches_is_not_a_failed_assignment(lab):
    client, root, _ = lab
    batch=upload(client,root,SERIES+'005,COc1ccc(F)cc1\n006,CCOc1ccc(F)cc1\n007,CCCOc1ccc(F)cc1\n').json()['batch_id']
    first=append_drawing(client,root,batch,CORE)
    second=append_drawing(client,root,batch,'[*:1]Oc1ccc(F)cc1',first)
    rows=client.get(root+'/revisions/'+second+'/workspace/variables').json()['rows']
    assert all(r['rebuilt'] for r in rows)
    assert not any(r['reasons'] for r in rows)
    assert [bool(r.get('retained')) for r in rows] == [True]*4+[False]*3
    assert [r['status'] for r in rows]==['review']*2+['verified']*5


def read_joint_object(data, ring):
    """Restore the two cut labels by the visible left/right marks, not atom order."""
    from markush.chemdraw import read_cdx_stream
    from markush.chem_depiction import fragment_endpoint_order
    params = Chem.CDXMLParserParams()
    params.format = Chem.CDXMLFormat.CDX
    # Generic * endpoints are intentionally indistinguishable before we restore
    # context. Sanitizing before applying the key erases the tetrahedral tag.
    params.sanitize = False
    binary = read_cdx_stream(data)
    assert b"R4" not in binary and b"R5" not in binary
    mol, = Chem.MolsFromCDXML(binary, params)
    conf = mol.GetConformer()
    cuts = sorted((conf.GetAtomPosition(a.GetIdx()).x, a.GetIdx())
                  for a in mol.GetAtoms() if not a.GetAtomicNum())
    assert len(cuts) == 2 and cuts[0][0] < cuts[1][0]
    for (_, idx), number in zip(cuts,fragment_endpoint_order(ring["figure"]),strict=True):
        mol.GetAtomWithIdx(idx).SetAtomMapNum(number)
    Chem.SanitizeMol(mol)
    return mol


def test_stereo_ring_source_projection_is_per_input_and_survives_export(lab):
    client, root, _ = lab
    inputs=['N[C@]1(COCC1)C#N','N[C@@]1(COCC1)C#N','N[C@]1(COCC1)C#N','NC1(COCC1)C#N','NC1(CC1)C#N']
    path=save_first(client,root,make_rows(inputs),CORE)+'/workspace/'
    view=client.get(path+'variables').json()
    assert all(row['rebuilt'] for row in view['rows'])
    c, = view['variables']
    assert [v['ids'] for v in c['values']]==[['001','003'],['002'],['004'],['005']]
    for row,original in zip(view['rows'],inputs):
        val=next(a for a in c['values'] if row['id'] in a['ids'])
        assert row['cells'][c['key']][0]['id']==val['id']
        ring=val['ring']
        outside='.'.join(('N' if a['element']=='N' else 'N#C')+f"[*:{a['map']}]" for a in ring['outside'])
        product=Chem.molzip(molecule(ring['figure']+'.'+outside))
        Chem.SanitizeMol(product)
        assert Chem.MolToSmiles(product)==Chem.MolToSmiles(molecule(original))
    for actual in [True,False]:
        result=client.post(path+'variables/word',json=dict(digest=view['digest'],variables=[c['key']],actual=actual,editable=True))
        assert result.status_code==200
        doc=Document(BytesIO(result.content))
        text=' '.join(p.text for p in doc.paragraphs)+' '.join(cell.text for t in doc.tables for row in t.rows for cell in row.cells)
        assert '(R)' in text and '(S)' in text and '001' in text and '002' in text
        with ZipFile(BytesIO(result.content)) as z:
            parts=[z.read(n) for n in z.namelist() if n.endswith('.bin')]
            assert len(parts)==4 and parts[0]!=parts[1]
            for embedded, value in zip(parts,c['values'],strict=True):
                ring = value['ring']
                figure = read_joint_object(embedded, ring)
                outside = '.'.join(('N' if a['element']=='N' else 'N#C')+f"[*:{a['map']}]" for a in ring['outside'])
                product = Chem.molzip(Chem.CombineMols(figure, molecule(outside)))
                Chem.SanitizeMol(product)
                assert all(Chem.MolToSmiles(product) == Chem.MolToSmiles(molecule(inputs[int(i)-1])) for i in value['ids'])
    manuscript=client.get(path+'manuscript').json()
    assert len(manuscript['actual_columns'][0]['values'])==4
    result=client.post(path+'manuscript/word',json=dict(digest=manuscript['digest'],variables=['0/R4'],sections=['actual','audit']))
    assert result.status_code==200


def test_reversed_old_port_order_merges_only_equivalent_occurrences():
    from markush.joint_values import shared_ring,display_review
    items=[]
    for i,term in enumerate(['C(C[*:4])OC[*:5]','C(C[*:5])OC[*:4]']):
        items.append(dict(id=i,term=term,lines=[2+i],ids=[str(i)],pending=[],ring=shared_ring(molecule(CORE),term)))
    columns=[dict(key='0/'+s,slot=s,group='g',values=items) for s in ['R4','R5']]
    rows=[dict(line=2+i,cells={'0/R4':[dict(id=i)],'0/R5':[dict(id=i)]}) for i in range(2)]
    display=display_review(dict(rows=rows,variables=columns))
    assert len(display['variables'][0]['values'])==1
    value,=display['variables'][0]['values']
    assert value['ids']==['0','1']
    assert all(row['cells']['0/R4+R5'][0]['id']==value['id'] for row in display['rows'])


def test_swap_unequal_ring_ends_keeps_source_stereo_and_counts(lab):
    client, root, _ = lab
    path = save_first(client, root, make_rows(['N[C@]1(COCC1)C#N']*2+['NC1(CC1)C#N','NC1(CCC1)C#N']), CORE)
    view = client.get(path+'/workspace/variables').json()
    row = view['rows'][0]
    assert row['swaps'] == [[4,5]]
    assert not view['rows'][2].get('swaps')
    args = dict(group=row['groups'][0], line=row['line'], operation='swap', pair=[4,5])
    plan = post(client, path+'/workspace/assignments/row-preview', json=args)
    new = root+'/revisions/'+apply(client, path, plan)
    after = client.get(new+'/workspace/variables').json()
    assert all(r['rebuilt'] for r in after['rows'])
    assert after['rows'][0]['restores'] == [[4,5]]
    a, = after['variables']
    assert len(a['values']) == 3
    item, = [v for v in a['values'] if v['ids']==['001','002']]
    assert item['ring']['stereo'] == 'S'


def test_cage_bond_distortion_is_reduced_without_graph_changes(monkeypatch):
    from markush.chem_depiction import prepare_substituent_depiction, rdCoordGen
    mol = molecule('C1C2CC3CC1CC(C2)C3[*:12]')
    before = Chem.MolToSmiles(mol)
    depiction, attachments = prepare_substituent_depiction(mol)
    conf = depiction.GetConformer()
    lengths = [(conf.GetAtomPosition(b.GetBeginAtomIdx()) - conf.GetAtomPosition(b.GetEndAtomIdx())).Length()
               for b in depiction.GetBonds()]
    assert min(lengths)>1.2 and max(lengths)<1.8
    assert len(attachments)==1 and attachments[0][0]==12
    assert Chem.MolToSmiles(mol) == before
    def unavailable(_):
        raise RuntimeError()
    monkeypatch.setattr(rdCoordGen,'AddCoords',unavailable)
    fallback,_ = prepare_substituent_depiction(mol)
    assert Chem.MolToSmiles(fallback) == Chem.MolToSmiles(depiction)


def test_shared_center_with_an_extra_terminal_site():
    from markush.joint_values import source_ring, ring_note
    from markush.chem_input import identity
    core = 'N[C@]([*:4])([*:5])[*:6]'
    term = 'C(C[*:4])OC[*:5]'
    for element, expected in [('F','N[C@]1(F)CCOC1'),('[H]','N[C@@H]1CCOC1'),('Cl','N[C@]1(Cl)CCOC1')]:
        group = dict(core=core, assignments={'001':[term,element+'[*:6]']})
        ring = source_ring(molecule(core), term, group, {}, '001', expected=identity(molecule(expected)))
        assert 'R6' in ring_note(ring)
        outside = '.'.join((element if a['element']=='R6' else 'N')+f"[*:{a['map']}]" for a in ring['outside'])
        product = Chem.molzip(molecule(ring['figure']+'.'+outside))
        Chem.SanitizeMol(product)
        assert identity(product) == identity(molecule(expected))


def test_bridge_common_terms_include_ordinary_sites_and_preserve_order_and_stereo():
    from markush.chemistry import rebuild
    from markush.site_equivalence import collapse
    from markush.stage1_candidates import solve_rows
    group = dict(core=normalize_markush_smiles("Fc1[n:1]c([*:1])ccc1C([*:4])([*:5])C1CC[*:13]CC1"),
                 x_sites=1, atom_choices={"X1": ["CH", "N"]})
    centers = ["C(C)", "C(C)(CC)", "C1(COCC1)", "[C@H](C)", "[C@@](C)(CC)", "C1(CC1)"]
    values = [f"Fc1{a}c({r})ccc1{b}C1CC{c}CC1" for a in "nc" for r in ["Cl", "Br"]
              for b in centers for c in "OS"]
    records = import_csv(make_rows(values).encode(), retain_unspecified=True)
    payload = dict(formula=group, records=records, history={}, protected=[])
    result = catalog(payload)
    assert len(result["auto"]) == len(values) and not result["families"]
    assert catalog(dict(payload, records=records[::-1]))["auto"] == result["auto"]
    for row in records:
        parts = result["auto"][row["id"]]
        assert rebuild(group["core"], parts, x_sites=1, atom_choices=group["atom_choices"],
                       input_key=row["key"]) == row["key"]
    auto, pending = solve_rows(group, records[:1])
    common = pending["001"]["unsplit"]
    assert "Cl[*:1]" in common
    for invalid in ["Br[*:1]", "C[*:4]", "Cl[*:1]", "X1=CH", "R13=S([*:2])[*:3]"]:
        pending["001"]["unsplit"] = [*common, invalid]
        assert not collapse(group, records[:1], auto, pending)


def test_expanded_formula_rechecks_symmetric_hydrogens_and_scopes_history():
    from markush.stage1_drawing import drawing_key, drawing_context
    from markush.workspace_proposals import evaluate
    from markush.assignment_trace import input_assignment_trace
    from test_drawing_rematch import retry
    before = dict(core=normalize_markush_smiles("Nc1ccc(C([*:4])([*:5])C#N)cc1"))
    after = dict(core=normalize_markush_smiles("Nc1ccc(C([*:4])([*:5])C#N)c([*:1])c1"))
    records = import_csv(make_rows(["Nc1ccc(C(C)C#N)cc1", "Nc1ccc(C(CC)(C)C#N)cc1",
                                    "Nc1ccc(C(CC)(C)C#N)c(Cl)c1"]).encode(), retain_unspecified=True)
    original = retry(before, records, [])["auto"]
    assert list(original) == ["001", "002"]
    groups = [dict(before, assignments=original)]
    old = drawing_key(before)
    history = {"001": dict(excluded_drawings=[old]), "002": dict(drawing=old, chosen=original["002"])}
    for prior in ({}, history):
        trial = retry(after, records, groups, history=prior)
        assert trial["auto_ids"] == ["001", "002", "003"] and not trial["families"]
        assert "[H][*:1]" in trial["auto"]["001"] and "Cl[*:1]" in trial["auto"]["003"]
        context = drawing_context(None, [], prior)
        context["previous"] = dict(groups=groups)
        assert evaluate(after, records, constraints=context)[1] == trial["auto"]
    group = dict(after, name="expanded", assignments=trial["auto"])
    terms = input_assignment_trace(records[0], dict(groups=[group]))["assignments"][0]["terms"]
    h = next(t for t in terms if t["slots"] == ["R1"])
    assert h["alignment"] == "equivalent" and h["mapping_count"] == 2
    assert retry(before, records, groups, history=history)["excluded_ids"] == ["001"]
    assert retry(after, records, groups, locked=["001"])["auto_ids"] == ["002", "003"]


def test_label_blocks_only_its_own_pair():
    records = import_csv(make_rows(["NC(C)(CC)OCCl", "N[C@](C)(CC)OCCl"]).encode(), retain_unspecified=True)
    for label in ["R1a", "环A"]:
        core = normalize_markush_smiles(f"NC([*:4])([*:5])OC[*:1] |$;;;;;;{label}$|")
        packet = dict(formula=dict(core=core), records=records, history={}, protected=[])
        assert catalog(packet)["auto_ids"] == ["001", "002"]
        bound = normalize_markush_smiles(f"NC([*:4])([*:5])OC[*:1] |$;;{label};;;;$|")
        assert not catalog(dict(packet, formula=dict(core=bound)))["auto"]
