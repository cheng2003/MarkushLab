"""Shared drawing batch fixtures and assertions."""
BASE = "O=C1CCCCN1c1cc({})ccc1Cl"


def csv(tails,base=BASE):
    return ("id,SMILES\n"+"".join(f"M{i},{base.format(v)}\n" for i,v in enumerate(tails))).encode()


def terms(trial,plan):
    picks=plan["options_by_id"]
    return {k:a for f in trial["families"] for o in f["options"] for k,a in o["assignments"].items()
            if picks.get(k)==o["key"]}


def request(trial,plan):
    picks=plan["options_by_id"]
    return dict(batches=[dict(strategy=plan["id"],ids=list(picks))],selections=[
        dict(family=f["key"],option=o["key"],ids=ids) for f in trial["families"] for o in f["options"]
        if (ids:=[k for k in f["ids"] if picks.get(k)==o["key"]])])
