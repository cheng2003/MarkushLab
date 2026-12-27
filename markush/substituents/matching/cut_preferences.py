"""Check explicit preferences against actual atom assignments in a proposed cut."""
from collections import Counter
import re

from rdkit import Chem

from markush.chemistry import ELEMENT_SYMBOLS, core_site_labels, direct_bond_type, molecule, split_linked_r_values
from markush.linked_r_batch import chain_sites, linked_r_chain
from . import cut_rules


# Match on the reassembled molecule so a group split between two sites is still
# visible. Atoms after the specified length establish context, not ownership.
_GROUPS = {
    "羰基": ("[CX3](=[OX1])", 2),
    "酯基中的羰基": ("[CX3](=[OX1])(-[OX2]-[#6])-[#6]", 2),
    "酰胺中的羰基": ("[CX3](=[OX1])-[NX3]", 2),
    "饱和碳": ("[C;X4]", 1),
    "亚甲基": ("[CH2;X4]", 1),
    "亚乙基": ("[CH2;X4]-[CH2;X4]", 2),
    "甲基": ("[CH3;X4]", 1),
    "乙基": ("[CH2;X4]-[CH3;X4]", 2),
    "甲氧基": ("[OX2;H0]-[CH3;X4]", 2),
    "乙氧基": ("[OX2;H0]-[CH2;X4]-[CH3;X4]", 3),
    "羟基": ("[OX2;H1]", 1),
    "氨基": ("[NX3;H2]", 1),
    "胺氮": (cut_rules.ANCHORS["胺氮"], 1),
    "硫": (cut_rules.ANCHORS["硫"], 1),
    "氨基氮": ("[NX3;H1,H2]", 1),
    "醚氧": (cut_rules.ANCHORS["醚氧"], 1),
    "连接氧": ("[OX2;H0]", 1),
    "氧": (cut_rules.ANCHORS["氧"], 1),
    "氮": (cut_rules.ANCHORS["氮"], 1),
    "氢": ("[1#1,0#1]", 1),
    "卤素": ("[F,Cl,Br,I]", 1),
    "卤原子": ("[F,Cl,Br,I]", 1),
    "苯基": ("[cH0]1[cH][cH][cH][cH][cH]1", 6),
    **{name: (symbol, 1) for name, symbol in zip("氟氯溴碘", ("F", "Cl", "Br", "I"))},
}
_QUERIES = {name: (Chem.MolFromSmarts(smarts), n) for name, (smarts, n) in _GROUPS.items()}
_QUERIES.update({name:(query,query.GetNumAtoms()) for name,query in cut_rules.WHOLE_GROUPS.items()})
_GROUP = "(" + "|".join([*_QUERIES, *cut_rules.SPECIAL, "单键直连"]) + ")"
_WHOLE = re.compile("|".join(sorted(cut_rules.WHOLE_GROUPS, key=len, reverse=True)))
_BICYCLE = re.compile(r"(?:双环|螺)\[[0-9.]+\]")
_PLACE = (r"(R[1-9]\d*|第[一二三四五六七八九1-9][段位]|靠近?母核|贴近母核|最?内侧|近端|"
          r"中间段?|最?外侧|远端|最?末端|末[位段]|最后一?[段位]?)")
_ASSIGN = re.compile(_PLACE + r"(?:变量)?(?:必须)?((?:只|仅)?(?:保留|留|放|填)|是|为|=)" + _GROUP)
_PLACE_GROUP = re.compile(r"(?:只把|把)?" + _GROUP + r"(?:给|归|留给|在|放在)" + _PLACE)
_ISOLATE = re.compile(_GROUP + r"(?:必须)?(?:单列|单独(?:列出|一段|一位|成段|成一段))")
_ALL = re.compile(r"(?:整批|所有编号|所有类别|全部编号|每条分子)(?:均|都)?[，,：:]?")


def site_names(core):
    return {f"R{i}": name for i, name in core_site_labels(core).items()} if core else {}


# Translate a complete token once. Sequential substitution corrupts swapped R1/R2,
# and a partial match could silently interpret a stale R10 as the displayed R1.
_LABEL = re.compile(r"(?:环)?[A-Za-z][A-Za-z0-9'_-]*")
_PORT = re.compile(r"R[1-9]\d*")


def site_instruction(text, labels):
    """Resolve visible site names before local parsing or sharing anonymous tool evidence."""
    text = re.sub(r"(?<!\d)1[,，]([234])[-–－]亚苯基",
                  lambda m:"邻间对"[int(m[1])-2]+"亚苯基",text)
    lookup = {name: key for key, name in labels.items()}
    if len(lookup) != len(labels):
        return None
    if all(k == v for k,v in labels.items()):
        if labels and any(token not in lookup and token.startswith(("环", "R"))
                          for token in _LABEL.findall(text)):
            return None
        return text
    if re.search(r"(?:环|[A-Za-z])\s+[A-Za-z0-9]", text):
        return None

    def resolve(match):
        token = match[0]
        if token not in lookup or (token in ELEMENT_SYMBOLS and not token.startswith("R")):
            raise ValueError
        return lookup[token]
    try:
        return _LABEL.sub(resolve, text)
    except ValueError:
        return None


def _displayed(text, labels):
    return _PORT.sub(lambda match: labels[match[0]], text)


def _site(place, sites):
    if place.startswith("R"):
        return place if place in sites else None
    if place.startswith("第"):
        index = "一二三四五六七八九".find(place[1])
        if index == -1:
            index = int(place[1])-1
        return sites[index] if index < len(sites) else None
    if place.startswith("中间"):
        return sites[1] if len(sites) == 3 else None
    if place.endswith(("母核", "内侧", "近端")):
        return sites[0]
    return sites[-1]


def _requirements(text, sites):
    # Require complete positive clauses. A negation, condition or example can
    # qualify later clauses and must not be silently discarded.
    clauses = [c.removeprefix("请") for c in re.split(r"[,，。；;、]", text) if c]
    if clauses and clauses[0] in ("从母核向外","由内向外","从内到外"):
        clauses = clauses[1:]
    result, remaining = cut_rules.edge_constraints(clauses,sites)
    if result is None:
        return []
    for clause in remaining:
        if not clause:
            continue
        clause = clause.removeprefix("请")
        if match := _ISOLATE.fullmatch(clause):
            result.append((None, match[1], True, clause))
            continue
        if match := re.fullmatch(_PLACE+r"(?:仅含|只含|为|是)(紧随其后的)?(?:一个|单个)杂原子(?:及其氢)?",clause):
            place, follows = match.groups()
            site = _site(place,sites)
            if not site or (follows and (not result or sites.index(site)==0
                    or not any(k==sites[sites.index(site)-1] for k,*_ in result))):
                return []
            result.append((site,"单个杂原子",True,clause))
            continue
        if match := _ASSIGN.fullmatch(clause):
            place, verb, group = match.groups()
            exact = verb.startswith(("只", "仅", "是", "为", "="))
        elif match := _PLACE_GROUP.fullmatch(clause):
            group, place = match.groups()
            exact = clause.startswith('只把')
        else:
            return []
        site = _site(place, sites)
        if not site:
            return []
        result.append((site, group, exact, clause))
    if any(cut_rules.REST.fullmatch(c) for c in clauses):
        if not set(sites[:-1]) <= {key for key,*_ in result} or sum(key==sites[-1] for key,*_ in result)!=1:
            return []
    return result


def _row_checks(core, parts, sites, requirements, atom_choices=None):
    mol, owned = cut_rules.trace(core, parts, sites, atom_choices)
    chain = set().union(*owned.values())
    for site, group, exact, _ in requirements:
        targets = (owned[site],) if site else owned.values()
        if group == "单键直连":
            values, _ = split_linked_r_values(parts)
            yield any(direct_bond_type(molecule(values[s])) == Chem.BondType.SINGLE
                      for s in ([site] if site else sites))
            continue
        if isinstance(group,(cut_rules.Boundary, cut_rules.Region)) or group in cut_rules.SPECIAL:
            if site is None or not exact:
                yield None
            else:
                yield cut_rules.evaluate(mol,owned,sites,site,group)
            continue
        query, size = _QUERIES[group]
        matches = [set(m[:size]) for m in mol.GetSubstructMatches(query) if chain.issuperset(m[:size])]
        if not matches and not site:
            # An unqualified demand to isolate a group may concern another
            # molecule or a different substituent on this scaffold.
            yield None
        else:
            yield any((m == target if exact else m <= target) for m in matches for target in targets)


INTERPRETABLE = (*_QUERIES, *cut_rules.SPECIAL, "单键直连")


# The model protocol carries a single positive rule for all selected rows.
# Reject qualifications it cannot encode, even if a simplified rule happens
# to fit one available cut exactly. Keep local trial inspection available.
_QUALIFIED = re.compile(
    r"待定|没想好|(?:未|没)(?:确|决|敲)?定|无偏好|人工(?:决定|选择|确认)|暂缓|"
    r"如果|假如|假设|若|只有|除非|否则|要是|只要|就|才|(?<!规)则|(?<!同)时|例外|除外|"
    r"除[^，。；,;]{0,40}(?:以外|之外|外)|不同情况|分情况|部分编号|个别|仅限|例如|比如|"
    r"不|并非|别把|禁止|无需|或是|或者|哪(?:头|边|侧|一栏|个位置)|怎么分|两种(?:切法|写法|方案)"
)
_ENGLISH_QUALIFIER = re.compile(
    r"\b(?:if|unless|otherwise|when|whenever|except|only when|instead|not|never|either|depending on)\b", re.I
)


# A whole clause specifying zero atoms at a named site is an affirmative
# constraint. It can be represented by a direct bond and must survive translation.
_ZERO_ATOMS = re.compile(r"(?:^|(?<=[,，。；;、]))" + _PLACE +
                         r"(?:不占(?:用)?(?:任何)?原子|为零个原子|含零个原子)(?=$|[,，。；;、])")


# A literal sequence of heavy atoms asserts connectivity. Segment features
# cannot prove it, even when atom counts and the rebuilt molecule agree.
_LITERAL = re.compile(r"(?:(?:Cl|Br|[BCNOFPSI])(?:H[0-9₀-₉]?)?[=()#–—-]*){2,}")


def needs_separate_choices(instruction):
    text = _ZERO_ATOMS.sub("", re.sub(r"\s+", "", instruction))
    shared_atom = len(set(_PORT.findall(text)))>1 and re.search(r"同一(?:颗|个)?(?:原子|氮|碳|氧|硫)", text)
    return bool(shared_atom or _QUALIFIED.search(text) or _ENGLISH_QUALIFIER.search(instruction) or _LITERAL.search(text))


def fact_grounded(value, text):
    """Require textual evidence for an exact fragment or a model's refinement."""
    name = value.removeprefix("仅").removeprefix("含").removeprefix("从").removeprefix("到")
    name = name.removesuffix("起").removesuffix("止")
    if _BICYCLE.fullmatch(name):
        return name in _BICYCLE.findall(text)
    if name in cut_rules.WHOLE_GROUPS:
        return name in _WHOLE.findall(text)
    # A component of a named unit is not an independent request. In
    # particular, halomethyl is neither a lone halogen nor a methyl.
    text = _WHOLE.sub(" ", text)
    if name in ("甲基", "乙基"):
        text = text.replace("亚"+name, "")
    if value == "仅碳":
        # A reference to a carbon chain is not a one-carbon constraint.
        return bool(re.search(r"(?:单|一(?:个|颗)?|1个|仅|只留|只取)碳(?!链|基)", text))
    if name != "NH" and name in text:
        return True
    if name in ("NH","亚甲基","甲基"):
        token = {"NH":"NH", "亚甲基":"CH[2₂]", "甲基":"CH[3₃]"}[name]
        return bool(re.search(r"(?<![A-Za-z0-9])" + token + r"(?![A-Za-z0-9₂₃])",text))
    if name == "碳碳三键":
        return "乙炔撑" in text or "三键的两个碳" in text
    if name == "氮及所连甲基":
        return "氮" in text and "甲基" in text.replace("亚甲基","")
    if name == "羰基碳":
        return "羰基" in text
    if name == "环碳":
        return "苯环" in text
    if value == "饱和碳链":
        return "烷基" in text or "烷链" in text
    if value == "环及全部外侧取代基":
        return "环" in text or "芳基" in text
    return value == "单键直连" and bool(re.search("单键|直连|零个原子|不占", text))


def _site_clauses(text, sites=()):
    """Bind explicit names first. Ordinal positions follow the drawn chain."""
    result = {}
    for clause in re.split(r"[，,。；;、\n]", text):
        tokens = list(_PORT.finditer(clause))
        if not tokens:
            places = {_site(m[1], sites) for m in re.finditer(_PLACE, clause)} if sites else set()
            if len(places) == 1 and None not in places:
                result.setdefault(places.pop(), []).append(clause)
            continue
        for i,token in enumerate(tokens):
            start = token.start() if i else 0
            end = tokens[i+1].start() if i+1<len(tokens) else len(clause)
            result.setdefault(token[0], []).append(clause[start:end])
    return {site:"，".join(clauses) for site,clauses in result.items()}


def _remainder(text):
    return any(w in text for w in ("其余", "剩", "余下", "后边", "后面", "整支", "其后", "其他", "后半"))


def available_conditions(vocabulary, text, sites=()):
    """Do not offer incidental elements or borrow evidence from a different site."""
    named = set(_PORT.findall(text))
    clauses = _site_clauses(text, sites)

    def supported(word, text):
        if fact_grounded(word, text):
            return True
        if word.startswith("仅") or word.endswith("直连") or word in ("氢","氘","氚"):
            return False
        # A general carbon boundary must include carbonyl and aromatic
        # carbons too. A shared character never licenses a narrower type.
        if word in ("含环","含芳环") and any(w in text for w in ("芳基","苯环")):
            return True
        return word == "含碳" and any(w in text for w in ("烷", "亚甲基", "亚乙基"))

    result = {}
    for site, words in vocabulary.items():
        if named and site not in named:
            continue
        evidence = clauses.get(site, text)
        result[site] = [word for word in words if supported(word, evidence)]
        if _remainder(evidence):
            result[site].append("其余")
    return result


def lesson_clauses(text, sites):
    """Every clause of a trial needs an address, including ordinal sites."""
    for clause in re.split(r"[，,。；;、\n]", text):
        if clause.strip() and not _site_clauses(clause, sites):
            return {}
    return _site_clauses(text, sites)


def _explains_clause(clause, words, site, sites):
    # Consume the complete clause. An unrecognised qualifier must not vanish
    # merely because the remainder happens to contain a supported predicate.
    clause = re.sub(r"\s+", "", clause).removeprefix("请")
    places = re.findall(_PLACE, clause)
    if not places or any(_site(p, sites) != site for p in places):
        return False
    clause = re.sub(_PLACE, "", clause)
    clause = re.sub(r"^(?:要求|希望|优先)?(?:取|选择|选|用|收下末尾|收下|收|放|偏向|保留|归|给|为|是|=)?(?:的|整段)?", "", clause)
    if clause in words:
        return True
    if clause == "碳链":
        return bool({"直链亚烷基", "饱和碳链"} & words)
    if clause in ("从芳环开始连同环上取代基一起保留", "芳环连同取代基归", "芳环及取代基"):
        return {"含芳环","环及全部外侧取代基"} <= words
    if clause.startswith(("单列", "仅留", "只留", "只取", "仅保留", "只保留")):
        exact = re.sub(r"^(?:单列|仅留|只留|只取|仅保留|只保留)的?", "", clause)
        return "仅" + exact in words
    for word in words:
        if word.startswith(("仅", "含")) and word[1:] == clause:
            return True
        if word.startswith("从") and word.endswith("起") and clause in (word[1:-1], word[:-1]+"开始"):
            return True
        if word.startswith("到") and word.endswith("止") and clause in (word[1:-1], word[:-1]+"结束"):
            return True
    return False


def covers_lesson(conditions, clauses, sites, *, demonstrated=None):
    """Require support in both directions, including for old single-turn replies."""
    if not clauses or clauses.keys() != conditions.keys():
        return False
    for site, text in clauses.items():
        words = conditions[site]
        parts = text.split("，")
        if not all(_explains_clause(part, words, site, sites) for part in parts):
            return False
        # Do not silently add another predicate on an otherwise named site.
        # Aromatic rings with all substituents require both measured facts.
        for word in words - (demonstrated or {}).get(site, set()):
            if not any(_explains_clause(part, {word}, site, sites)
                       or (_explains_clause(part, words, site, sites)
                           and not _explains_clause(part, words - {word}, site, sites))
                       for part in parts):
                return False
    return True


def correction_terms(alternatives, vocabulary, instruction):
    """A changed site must have its own unambiguous supporting clause."""
    result = {}
    for site,clause in _site_clauses(instruction).items():
        words = alternatives.get(site, set()).intersection(vocabulary.get(site, ()))
        grounded = [word for word in sorted(words) if fact_grounded(word, clause)]
        if grounded:
            result[site] = grounded
    return result


def fact_conditions(raw, vocabulary, resolved, core):
    """The model can only conjoin measured predicates. It cannot name a row or submit chemistry."""
    if not resolved or needs_separate_choices(resolved) or not isinstance(raw, dict) or not 1 <= len(raw) <= 12:
        raise ValueError
    named = set(_PORT.findall(resolved))
    if (named and named != raw.keys()) or not raw.keys() <= vocabulary.keys():
        raise ValueError
    conditions = {}
    for key, values in raw.items():
        if (not isinstance(values, list) or not 1 <= len(values) <= 6
                or any(not isinstance(v, str) for v in values)
                or len(set(values)) != len(values)):
            raise ValueError
        invalid = set(values) - set(vocabulary[key])
        if invalid:
            incomplete = {"仅","含","从","到"} | {term[1:] for term in vocabulary[key]
                                                   if term.startswith(("仅","含"))}
            if invalid <= incomplete and vocabulary[key]:
                # A bare name or operator has no meaning. Request another complete
                # expression without applying or echoing any model text.
                return None
            raise ValueError
        if "其余" in values:
            if len(values)!=1 or any(not words for words in conditions.values()):
                raise ValueError
            conditions[key] = frozenset()
        else:
            conditions[key] = frozenset(values)
    if not any(conditions.values()):
        raise ValueError
    # Neither the first turn nor a refinement may drop a named unit.
    asserted = {v[1:] for words in conditions.values() for v in words if v.startswith(("仅", "含"))}
    if not (set(_WHOLE.findall(resolved)) | set(_BICYCLE.findall(resolved))) <= asserted:
        raise ValueError
    for match in _ZERO_ATOMS.finditer(re.sub(r"\s+", "", resolved)):
        sites = chain_sites(linked_r_chain(molecule(core)))
        if not sites or "单键直连" not in conditions.get(_site(match[1], sites), ()):
            raise ValueError
    return conditions


def preference_veto(instruction, core, proposal, *, atom_choices=None):
    """A known clause may veto, never certify, an otherwise unparsed instruction."""
    for clause in dict.fromkeys([instruction, *re.split(r"[,，。；;、]", instruction)]):
        if clause.strip() and check_preference(clause, core, proposal, atom_choices=atom_choices)[0] is False:
            return True
    return False


def verify_interpretation(conditions, core, trials, original, *, atom_choices=None):
    """An interpretation is a hypothesis for a human to confirm, never a saved preference."""
    labels = site_names(core)
    visible = original
    original = site_instruction(original, labels)
    if (original is None or needs_separate_choices(original)
            or not isinstance(conditions, dict) or not 1 <= len(conditions) <= 12):
        raise ValueError
    sites = chain_sites(linked_r_chain(molecule(core)))
    for match in _ZERO_ATOMS.finditer(re.sub(r"\s+", "", original)):
        if conditions.get(_site(match[1],sites)) != "单键直连":
            raise ValueError
    mentioned = set(_PORT.findall(original))
    positional = any(not place.startswith("R") for place in re.findall(_PLACE, original))
    if (not conditions.keys() <= set(sites) or (mentioned and not positional and mentioned != conditions.keys())
            or not mentioned <= conditions.keys()
            or any(value not in (*INTERPRETABLE, "其余") for value in conditions.values())
            or ("其余" in conditions.values() and
                (set(conditions)!=set(sites) or conditions.get(sites[-1])!="其余"
                 or list(conditions.values()).count("其余")!=1))):
        raise ValueError
    if _BICYCLE.search(original) or not set(_WHOLE.findall(original)) <= set(conditions.values()):
        raise ValueError
    # The compact legacy reply must not substitute a different chemical
    # group for an explicitly named one, even if that cut also rebuilds.
    evidence = _site_clauses(original, sites)
    supported_terms = set()
    for site,value in conditions.items():
        clause = evidence.get(site, original)
        if value == "其余" and not any(fact_grounded(term,clause) for term in INTERPRETABLE):
            continue
        if value == "其余":
            return None
        if (fact_grounded(value, clause) or
                (value == "亚甲基" and re.search(r"(?:一个|一颗|1个)饱和碳", clause)) or
                (value == "单键直连" and "只连接" in clause)):
            supported_terms.add(site)
        elif not _remainder(clause) or any(
                fact_grounded(term,clause) for term in INTERPRETABLE):
            return None
    if not supported_terms:
        return None
    clauses = [f"{k}为{conditions[k]}" for k in sites if k in conditions and conditions[k] != "其余"]
    if not clauses:
        raise ValueError
    if "其余" in conditions.values():
        clauses.append("其余归"+sites[-1])
    text = _displayed("，".join(clauses), labels)
    matches = {t["trial"]:check_preference(text,core,t["proposal"],atom_choices=atom_choices)[0]
               for t in trials if t["passed"]}
    supported = [n for n,ok in matches.items() if ok]
    number = supported[0] if len(supported)==1 and None not in matches.values() else None
    if number is not None:
        candidate = next(t for t in trials if t["trial"] == number)
        if (candidate.get("preference_conflict")
                or sum(t.get("preference_match") is True for t in trials)>1
                or preference_veto(visible, core, candidate["proposal"], atom_choices=atom_choices)):
            raise ValueError
    return dict(conditions={labels[k]:v for k,v in conditions.items()}, trial=number)


def check_preference(instruction, core, proposal, *, atom_choices=None):
    """Return (match, reason). An inconclusive check is never positive evidence."""
    labels = site_names(core)
    instruction = site_instruction(instruction, labels)
    text = re.sub(r"\s+", "", instruction or "").removeprefix("请")
    if not text or not core or not proposal["assignments"]:
        return None, ""
    scope = _ALL.match(text)
    if scope:
        text = text[scope.end():]
    elif len(proposal["classes"]) != 1:
        return None, ""
    try:
        edges = linked_r_chain(molecule(core))
        if not edges:
            return None, ""  # forks, cycles and multiple chains have no single outer end
        sites = chain_sites(edges)
        requirements = _requirements(text, sites)
        if not requirements:
            return None, ""
        counts = [0] * len(requirements)
        unknown = False
        # Repeated whole assignments have identical atom provenance, even if
        # hundreds of different identifiers share the same chosen fragments.
        for parts, n in Counter(map(tuple, proposal["assignments"].values())).items():
            for i, ok in enumerate(_row_checks(core, parts, sites, requirements, atom_choices)):
                if ok is False:
                    counts[i] += n
                elif ok is None:
                    unknown = True
    except (ValueError, RuntimeError):
        return None, ""
    reason = "，".join(f"{count} 条不符合「{_displayed(rule[3], labels)}」" for count, rule in zip(counts, requirements) if count)
    if reason:
        return False, reason
    return (None if unknown else True), ""
