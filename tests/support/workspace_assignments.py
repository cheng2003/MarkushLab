"""Shared workspace assignments fixtures and assertions."""
from tests.support.workspace_review import save_first


SERIES = "ID,SMILES\n01,Cc1ccc(C)cc1\n02,CCc1ccc(CC)cc1\n03,Cc1ccc(F)cc1\n04,Cc1ccc(F)cc1\n05,CCC\n06,bad\n"


CORE = "[*:1]c1ccc([*:2])cc1"


def setup(client, root):
    base = save_first(client, root, SERIES, CORE)
    view = client.get(base+"/workspace/variables").json()
    assert [r["status"] for r in view["rows"]] == [
        "verified", "verified", "ambiguous", "ambiguous", "unassigned", "invalid"], view
    assert view["counts"]["ambiguous"] == 2 and sum(view["counts"].values()) == 6
    row = view["rows"][2]
    assert row["candidates"] == 2
    return base, dict(line=row["line"], group=row["candidate_groups"][0])
