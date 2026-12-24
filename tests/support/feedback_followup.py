"""Shared feedback followup fixtures and assertions."""
from rdkit import Chem
from tests.support.workspace_v2 import post, wait


def make_rows(smiles):
    return 'ID,SMILES\n'+''.join(f'{i:03d},{s}\n' for i,s in enumerate(smiles,1))


def append_drawing(client,root,batch,core,prior=None):
    path = root+'/batches/'+batch+'/drawing'
    task = post(client,path,json=dict(core=core, expected_head=prior))
    wait(client,root+'/jobs/'+task['job_id'])
    plan = post(client,path+'/preview',json=dict(job_id=task['job_id'],expected_head=prior))
    return post(client,path+'/apply',json=dict(expected_head=prior,preview_id=plan['preview_id'],confirmed=True))['revision_id']


def read_joint_object(data, ring):
    """Restore the two cut labels by the visible left/right marks, not atom order."""
    from markush.exports.chemdraw import read_cdx_stream
    from markush.chem.depiction import fragment_endpoint_order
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
