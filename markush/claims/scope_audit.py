import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product

from .scope_combinations import CombinationSpace
from markush.storage import encode
from .clauses import has_all_slots, scope_slots
from markush.chemistry import molecule, rebuild
from .outline import stage1_draft
from markush.exports.drafts import stage1_claim_body
from markush.substituents.fragments.split import rejoin_template
from markush.chem.term_semantics import ChemicalExclusion
from .upper_layering import canonical, option_values

MAX_SCOPE_COMBINATIONS = 2400
MAX_SCOPE_EXAMPLES = 3
SCOPE_SECONDS = 5
LARGE_DOMAIN_PROBES = 16
MAX_MATRIX_CELLS = 36
STOP_MESSAGES = {
    "sample": "取值组合较多，已抽查已列组合附近的搭配，其余组合尚未核对。",
    "budget": "本次已达到组合核算上限，仍有取值未核对。",
    "timeout": "本次已达到核算时限，仍有取值未核对。",
    "capacity": "本稿续算记录已达容量上限，未核对的组合仍待确认。",
}


def _independent_children(definition, stop, memo=None):
    """Restore concrete parent terms implied by freely combined child columns.

    Nested paragraphs enumerate actual rows. Explicit parent combination limits
    also constrain the whole fragment, including any of its child positions.
    """
    if definition["combination_limits"] is not None or definition["partial"]:
        return
    for child in definition.get("children", ()):
        if child.get("parent_id") or child.get("display_mode") != "independent":
            continue
        rows = {tuple(option_values(option)) for option in child["options"]}
        columns = [sorted(set(col), key=lambda v: v or "") for col in zip(*rows, strict=True)]
        for values in product(*columns):
            if values in rows:
                continue
            cache_key = sha256(encode([child["scaffold"],child["site"],values]).encode()).hexdigest() if memo else None
            if memo and cache_key in memo.children:
                stop(cached=True)
                memo.hits += 1
                yield memo.children[cache_key]
                continue
            if stop():
                return
            try:
                fragment = molecule(rejoin_template(child["scaffold"], values))
            except (ValueError, RuntimeError, KeyError, IndexError) as error:
                raise ValueError("子变量独立组合不能完整还原，请核对实际配对。") from error
            marks = [a for a in fragment.GetAtoms() if not a.GetAtomicNum()] if fragment is not None else []
            if len(marks) != 1 or marks[0].GetAtomMapNum() != 1:
                raise ValueError("子变量独立组合的连接端点不完整，请核对实际配对。")
            marks[0].SetAtomMapNum(child["site"])
            term = canonical(fragment)
            if memo:
                memo.children[cache_key] = term
            yield term


@dataclass
class _Domain:
    definition: dict
    required: frozenset
    options: dict
    info: dict
    conditions: list
    seen: set = field(default_factory=set)
    seed: tuple | None = None
    expanded: bool = False
    chemistry_key: bytes = b""

    def excluded(self, parts):
        return any(tuple(t for t in parts if t in domain) not in allowed for domain,allowed in self.conditions)

    def mark(self, reason):
        if reason not in self.info["stop_reasons"]:
            self.info["stop_reasons"].append(reason)

    def add_count(self, count):
        previous = self.info["candidate_combinations"]
        # Avoid silently rounding very large integers in the browser.
        self.info["candidate_combinations"] = (
            previous+count if previous is not None and count is not None and previous+count<2**53 else None)


class _Audit:
    def __init__(self, targets, limit, matrix, memo=None):
        self.memo = memo
        self.novel = 0
        self.targets, self.limit = targets, limit
        self.products = defaultdict(set)
        self.listed = {}
        self.extras = defaultdict(set)
        self.examples = {}
        self.matrix = [] if matrix else None
        self.attempted = self.child_attempts = 0
        self.deadline = time.monotonic()+SCOPE_SECONDS if memo is None else None

    def expired(self):
        return self.deadline is not None and time.monotonic()>=self.deadline

    def unavailable(self, domain):
        # Check only when a *new* tuple needs work. Finishing exactly at the
        # budget must not invalidate a completed claim.
        if self.memo and self.memo.full:
            domain.mark("capacity")
        elif self.novel>=self.limit:
            domain.mark("budget")
        elif self.expired():
            domain.mark("timeout")
        else:
            if self.deadline is None:
                self.deadline = time.monotonic()+self.memo.seconds
            self.novel += 1
            return False
        return True

    def check(self, domain, parts, *, witness=False):
        if parts in domain.seen:
            return True
        cache = self.memo.products if self.memo else {}
        token = None
        if self.memo:
            if not domain.chemistry_key:
                d = domain.definition
                domain.chemistry_key = encode([d["core"],d["x_sites"],d["atom_choices"]]).encode()
            token = sha256(domain.chemistry_key+encode(parts).encode()).hexdigest()
        if token not in cache and self.unavailable(domain):
            return False
        domain.seen.add(parts)
        d, info = domain.definition,domain.info
        claim = d["claim_id"]
        self.attempted += 1
        info["attempted_combinations"] += 1
        excluded = domain.excluded(parts)
        if excluded and witness:
            info["review"].append("正文的适用条件排除了该条款中已列的组合。")
        try:
            if token in cache:
                self.memo.hits += 1
                key = cache[token]
                if key is None:
                    raise ChemicalExclusion("该搭配不满足通式的化学条件。")
            else:
                key = rebuild(d["core"],parts,x_sites=d["x_sites"],atom_choices=d["atom_choices"])
                if self.memo:
                    cache[token] = key
        except ChemicalExclusion as error:
            if self.memo:
                cache[token] = None
            # An impossible cross-product is a checked tuple. An explicitly
            # listed tuple must still reconstruct, even if it is impossible.
            info["checked_combinations"] += 1
            info["excluded_combinations"] += 1
            if witness:
                info["review"].append(f"正文列出一组无法按通式回拼的取值。{error}")
            return True
        except (ValueError, RuntimeError) as error:
            # Do not count an interrupted calculation as a chemical result.
            # Bound examples, keep all counts and do not expose raw diagnostics.
            info["failed_combinations"] += 1
            if len(info["failed_examples"]) < MAX_SCOPE_EXAMPLES:
                info["failed_examples"].append(dict(group=d["name"], fragments=parts, witness=witness,
                                                     error_type=type(error).__name__))
            return True
        info["checked_combinations"] += 1
        if excluded:
            info["review"].append("正文的缺省条件排除了可以回拼的取值，请核对限制。")
            return True
        if witness and domain.seed is None:
            domain.seed = parts
        observed = self.listed.get((d["name"], d["core"]))
        products = observed(parts, key, info["review"]) if observed else (key,)
        for key in products:
            self.products[claim].add(key)
            if not d["partial"] and claim in self.targets and key not in self.targets[claim]:
                domain.expanded = True
                self.extras[claim].add(key)
                item = dict(smiles=key,claim_id=claim,group=d["name"],fragments=parts)
                # A repeated structure can have multiple claim occurrences. Report
                # its identity once, without allocating an example for every product.
                if key not in self.examples and len(self.examples)<MAX_SCOPE_EXAMPLES:
                    self.examples[key] = {**item,"claim_ids":[]}
                if key in self.examples and claim not in self.examples[key]["claim_ids"]:
                    self.examples[key]["claim_ids"].append(claim)
                if self.matrix is not None and len(self.matrix)<MAX_MATRIX_CELLS:
                    self.matrix.append(item)
        return True

    def witnesses(self, domain):
        d, info = domain.definition, domain.info
        limits = d["combination_limits"]
        candidates = d["witness_candidates"] if limits is None else limits
        if limits is not None:
            domain.add_count(len({tuple(sorted(row)) for row in limits}))
        for row in candidates:
            parts = tuple(sorted(row))
            if not has_all_slots(parts,domain.required,domain.options):
                info["review"].append("正文已列取值缺少连接位或引用的片段。")
            elif not self.check(domain,parts,witness=True):
                break

    def remaining(self, domain):
        """Yield only novel combinations. Finite small domains run to completion."""
        d, info = domain.definition, domain.info
        if d["combination_limits"] is not None:
            return
        if d["partial"] or info["stop_reasons"]:
            domain.add_count(None)
            return

        def child_stop(*, cached=False):
            if not cached and self.unavailable(domain):
                return True
            self.child_attempts += 1
            return False

        try:
            additional = sorted(set(_independent_children(d,child_stop,self.memo)))
            if additional:
                domain.required,domain.options = scope_slots(d,additional)
        except ValueError as error:
            info["review"].append(str(error))
            domain.add_count(None)
            return
        if info["stop_reasons"]:
            domain.add_count(None)
            return
        space = CombinationSpace(domain.required,domain.options)
        count = space.count(self.expired)
        domain.add_count(count)
        if count==len(domain.seen):
            return
        large = count is not None and count>(MAX_SCOPE_COMBINATIONS if self.memo else self.limit)
        probes = 0
        # On an oversized domain, a lexicographic prefix can consist entirely
        # of impossible X/R combinations. Probe neighbours of a real witness
        # first. Skipped combinations are never certified as checked.
        if large and domain.seed:
            for parts in space.neighbours(domain.seed):
                if self.expired() or probes>=LARGE_DOMAIN_PROBES:
                    break
                if parts not in domain.seen and not domain.excluded(parts):
                    yield parts
                    probes += 1
        for parts in space.combinations(self.expired):
            if parts in domain.seen:
                continue
            if not self.memo and large and domain.expanded and probes>=LARGE_DOMAIN_PROBES:
                domain.mark("sample")
                return
            yield parts
            probes += 1
        if count!=len(domain.seen) and self.expired():
            domain.mark("timeout")
        elif count is not None and count!=len(domain.seen):
            info["review"].append("候选取值数与实际核对组数不一致。")


def audit_stage1_scope(records, rules, listed_structures, *, limit=MAX_SCOPE_COMBINATIONS, content=None,
                       claim_ranges=None, memo=None, input_chirality=None):
    """Check each clause independently. Only independent clauses cover the input batch."""
    if content is None:
        content = stage1_claim_body(rules,stage1_draft(rules),include_scope=True)
    expected = {row["id"]:row["key"] for row in records if not row["problems"]}
    ranges = {item["claim_id"]:item for item in claim_ranges or ()}
    independent = [c["id"] for c in rules["claims"] if not c.get("parent")]
    targets = {key:set(item["structures"]) for key,item in ranges.items()}
    if not ranges and len(independent)==1:
        targets[independent[0]] = set(listed_structures)
    checks = {}
    for number,claim in enumerate(rules["claims"],1):
        key = claim["id"]
        checks[key] = dict(claim_id=key,number=number,parent=claim.get("parent"),checked_combinations=0,
                           attempted_combinations=0,excluded_combinations=0,failed_combinations=0,failed_examples=[],
                           candidate_combinations=0,stop_reasons=[],limited_groups=[],conditional_groups=[],review=[])
        if key not in targets or (ranges and ranges[key].get("listing_truncated")):
            checks[key]["review"].append("条款的结构清单尚未核全。")
        if claim.get("text"):
            checks[key]["review"].append("存在自由文字限定，需要核对其完整范围。")
    review,prepared = [],[]
    if not content["text_audit"]["ok"]:
        review.append("成文有限片段或图示引用存在待核对项。")
    if rules["scope"]!="finite":
        review.append("当前为部分核算，需确认完整范围。")
    for d in sorted(content["scope_definitions"],key=lambda d:bool(d["parent"])):
        info = checks[d["claim_id"]]
        if d["open_text"]:
            info["candidate_combinations"] = None
            info["review"].append("存在自由文字限定，需要核对其完整范围。")
            continue
        try:
            required,options = scope_slots(d)
        except ValueError as error:
            info["candidate_combinations"] = None
            info["review"].append(str(error))
            continue
        if d["partial"]:
            info["review"].append("存在未能完整核算的子定义或连接，已列具体取值可单独核对。")
        if d["combination_limits"] is not None:
            info["limited_groups"].append(d["name"])
        conditions = [({t for row in rows for t in row},set(rows)) for rows in d["conditions"]]
        if d.get("applicability_review"):
            info["review"].append(d["applicability_review"])
        if conditions or d.get("applicability_review"):
            info["conditional_groups"].append(d["name"])
        prepared.append(_Domain(d,required,options,info,conditions))

    matrix = (len(prepared)==1 and len(checks)==1 and len(prepared[0].required)==2
              and not prepared[0].definition["x_sites"] and not prepared[0].definition.get("children"))
    # Absence from a truncated list does not prove a structure is extra.
    comparable = {k:v for k,v in targets.items() if not ranges.get(k, {}).get("listing_truncated")}
    audit = _Audit(comparable,limit,matrix,memo)
    if input_chirality:
        from markush.chem.input_chirality import listed_products
        audit.listed = {(g["name"], g["core"]): listed_products(g, input_chirality, expected)
                        for g in rules["groups"]}
    for domain in prepared:
        audit.witnesses(domain)
    # Prioritize all listed rows, then give each domain a turn before spending
    # the shared budget on further cross-products of an earlier claim.
    active = deque((d,audit.remaining(d)) for d in prepared)
    while active:
        domain,iterator = active.popleft()
        parts = next(iterator,None)
        if parts is not None and audit.check(domain,parts):
            active.append((domain,iterator))

    globally_valid = not review
    extra_keys = set()
    for key,info in checks.items():
        actual, target = audit.products[key],targets.get(key,set())
        if failures := info["failed_combinations"]:
            info["review"].insert(0, f"有 {failures} 组取值因回拼异常尚未核完，不能据此排除。")
        elif not info["checked_combinations"]:
            info["review"].append("没有可核对的正文组合。")
        finished = globally_valid and not info["stop_reasons"]
        if finished and not info["review"] and target-actual:
            info["review"].append(f"正文漏列 {len(target-actual)} 个已限定结构。")
        info["review"] = list(dict.fromkeys(info["review"]))
        extras = audit.extras[key]
        extra_keys.update(extras)
        info.update(complete=finished and not info["review"],expected_count=len(target),
                    matched_count=len(target & actual),extra_count=len(extras),
                    stop_notes=[STOP_MESSAGES[r] for r in info["stop_reasons"]],
                    extra_digest=sha256("\n".join(sorted(extras)).encode()).hexdigest() if extras else None)
        review.extend(f"权利要求 {info['number']} · {item}" for item in info["review"])
    complete = bool(prepared) and all(c["complete"] for c in checks.values())
    covered = set().union(*(audit.products[key] for key in independent))
    remaining_ids = [identifier for identifier,key in expected.items() if key not in covered]
    reasons = sorted({r for c in checks.values() for r in c["stop_reasons"]})
    return {
        "complete":complete, "claim_checks":list(checks.values()),
        "covered_ids":[identifier for identifier,key in expected.items() if key in covered],
        "missing_ids":remaining_ids if complete else [], "unverified_ids":remaining_ids if not complete else [],
        "input_issue_count":len(records)-len(expected),
        "extra_examples":list(audit.examples.values()), "extra_count":len(extra_keys),
        "matrix_examples":audit.matrix,
        "limited_groups":list(dict.fromkeys(name for key in independent for name in checks[key]["limited_groups"])),
        "attempted_combinations":audit.attempted, "child_combinations":audit.child_attempts,
        "checked_combinations":sum(c["checked_combinations"] for c in checks.values()),
        "excluded_combinations":sum(c["excluded_combinations"] for c in checks.values()),
        "failed_combinations":sum(c["failed_combinations"] for c in checks.values()),
        "work_limited":bool(reasons), "stop_reasons":reasons,
        "examples_limited":len(extra_keys)>len(audit.examples), "review":list(dict.fromkeys(review)),
    }
