"""Artificial fixtures. Each target is specified independently of the matcher."""
from itertools import product

PAIR = "Fc1cc([*:1][*:2])ccc1[*:3]"
TAILS = "CCO CCN CCCl CCBr CCF CCS OCC OCS NCN NCC NCO COC CNC CSC OCO".split()
OTHERS = ("Cl Br C CC CCC CCCC CCCCC C(C)C C(C)(C)C C#N O OC OCC OCCC N NC NCC N(C)C S SC "
          "C1CC1 C1CCC1 C1CCCC1 C1CCCCC1 C(=O)C C(=O)N C(=O)O").split()
CHAIN = "O=C1CCCCN1c1cc({})ccc1Cl"
MULTI = CHAIN.format("[*:17][*:4][*:33]")
REMOTE = "NC([*:4])([*:5])c1cc([*:1][*:2])ccc1Cl"
ADJACENT = "NC([*:6])C([*:7])C#N"
BRIDGE = "NC([*:4])([*:5])C([*:6])([*:7])C1CC[*:13]CC1"


def series(name):
    if name == "complex":
        return MULTI, [CHAIN.format(t) for t in ("OCNC(=O)C", "OCCNC(=O)C", "OCCCNC(=O)CC", "OCCNC(=O)C")]
    if name == "12":
        return PAIR, [f"Fc1cc(CCO)ccc1{b}" for b in OTHERS[:12]]
    if name == "400":
        return PAIR, [f"Fc1cc({a})ccc1{b}" for b, a in product(OTHERS, TAILS)][:400]
    if name == "remote":
        return REMOTE, [f"NC(C)(CC)c1cc({a})ccc1Cl" for a in
                        ("OCC", "OC(F)C", "O[C@H](F)C", "O[C@@H](F)C", "[C@H](O)F", "C(O)F")]
    if name == "adjacent":
        return ADJACENT, ["NC1C(C#N)CCO1", "NC1C(C#N)OCC1", "NC1C(C#N)CCC1",
                          "N[C@H]1[C@@H](C#N)CCO1", "N[C@@H]1[C@@H](C#N)CCO1"]
    if name == "bridge":
        return BRIDGE, [f"NC(F)(Cl)C(C)({a})C1CC{b}CC1" for a, b in product(("C", "CC"), ("O", "S"))]
    if name == "same":
        return "NC([*:4])([*:5])C#N", ["NC(C)C#N", "NC(C)(CC)C#N", "NC1(CC1)C#N", "NC1(CCC1)C#N"]
    if name == "nonadjacent":
        return "NC([*:6])CC([*:7])C#N", ["NC1CC(C#N)CCO1"]
    if name in ("5", "6", "7"):
        n = int(name)
        pairs = "".join(f"C([*:{2*i+1}])([*:{2*i+2}])" for i in range(n))
        return "N" + pairs + "C#N", ["N" + "C(F)(Cl)" * n + "C#N"]
    raise KeyError(name)


def table(values):
    return "ID,SMILES\n" + "".join(f"{i:03d},{s}\n" for i, s in enumerate(values, 1))


def batch_request(trial):
    choices = [*trial["position_choices"], *trial.get("batch_cuts", {}).get("plans", [])]
    plan = max(choices, key=lambda p: len(p["options_by_id"]))
    picks = plan["options_by_id"]
    selections = [dict(family=f["key"], option=o["key"], ids=ids)
                  for f in trial["families"] for o in f["options"]
                  if (ids := [k for k in f["ids"] if picks.get(k) == o["key"]])]
    return dict(selections=selections, batches=[dict(strategy=plan["id"], ids=list(picks))]
                if plan in trial.get("batch_cuts", {}).get("plans", []) else [])
