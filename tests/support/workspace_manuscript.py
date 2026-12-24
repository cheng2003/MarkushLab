"""Shared workspace manuscript fixtures and assertions."""
from tests.support.workspace_review import save_first


SAMPLES = ("ID,SMILES\n001,COc1ccc(F)cc1\n002,CCOc1ccc(F)cc1\n003,CCCOc1ccc(F)cc1\n"
           "004,CCOCCOc1ccc(F)cc1\n005,FC1=CC=C(OCc2ccccc2)C=C1\n")


PAIR = ("ID,SMILES\n01,COc1ccc(F)cc1\n02,CCOc1ccc(Cl)cc1\n03,CCCOc1ccc(F)cc1\n"
        "04,c1ccc(COc2ccc(Cl)cc2)cc1\n")


def manuscript(client, root, pairs=False):
    base = save_first(client, root, PAIR, "[*:1]Oc1ccc([*:2])cc1") if pairs else save_first(client, root, SAMPLES)
    url = base+"/workspace/manuscript"
    response = client.get(url)
    assert response.status_code == 200, response.text
    return url, response.json()
