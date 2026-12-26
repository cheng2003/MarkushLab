"""Preview the reference claims that match an explicit drafting instruction."""
from collections.abc import Iterable
from itertools import groupby
import re
import sqlite3
import unicodedata

from .storage import tokens

VALUES = {
    "N": ("N", "氮原子", "氮", "nitrogen", "a nitrogen atom"),
    "O": ("O", "氧原子", "氧", "oxygen", "an oxygen atom"),
    "S": ("S", "硫原子", "硫", "sulfur"),
    "CH": ("CH", "次甲基", "methine"), "CH2": ("CH2", "亚甲基", "methylene"),
    "NH": ("NH",), "H": ("H", "氢原子", "氢", "hydrogen"),
    "F": ("F", "氟", "fluoro"), "Cl": ("Cl", "氯", "chloro"),
    "OH": ("OH", "羟基", "hydroxy", "hydroxyl"), "甲基": ("CH3", "甲基", "methyl"),
}
VALUE_KEYS = {alias.lower(): value for value, aliases in VALUES.items() for alias in aliases}


def alternatives(values: Iterable[str]):
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


SITE = r"(?:[XW](?:\d+[a-z]?)?|[RLA][a-z]{0,2}\d+[a-z]?)"
BIND = r"\s*(?:=|is\b|设为|改为|固定|锁定|限定|收窄|必须|只允许|只能|只取|仅为|仅取|为|是)\s*"
BINDING = re.compile(rf"(?<![A-Za-z0-9])(?P<site>{SITE}){BIND}", re.I)
GUIDED_VALUE = re.compile(rf"(?:(?:是|为|成|用)\s*)?(?P<value>{alternatives(VALUE_KEYS)})(?![A-Za-z0-9])", re.I)
QUALIFIER = re.compile(r"排除|不得|不要|不能|不含|不允许|except|\bnot\b", re.I)
VALUE_END = (r"(?=$|[.;:]|,\s*(?:and\b|wherein\b|其中|且|[A-Za-z]+\d+\s+is\b))"
             r"(?![,.;:]?\s*(?:or\b|and/or\b|或|及/或|和/或|任选))")
TOPICS = (
    ("双环杂芳基的限定写法", r"双环杂芳|杂芳基并|bicyclic heteroaryl",
     ("双环杂芳基", "杂芳基并", "bicyclic heteroaryl")),
    ("亚烷基连接臂的限定写法", r"亚烷基|alkylene", ("亚烷基", "alkylene")),
    ("含氮螺环的分层写法", r"螺环|(?:共用|共享|共占).{0,7}原子|spiro",
     ("螺环", "spiro", "spirofused", "spirocyclic", "azaspiro", "diazaspiro", "triazaspiro")),
    ("连接链收窄到固定长度的写法", r"(?:碳链|连接链|连接臂|链长).{0,18}(?:长度|链长|固定|单一)|fixed linker length",
     ("碳链长度", "linker length", "alkylene chain", "n is 1", "n is 2", "methylene")),
)

CN_CLAIM_PAGES = re.compile(r"权\s*利\s*要\s*求\s*书\s*1\s*/\s*(\d+)\s*页")
EN_CLAIMS = re.compile(r"(?im)^[ \t]*(?:claims[ \t]*$|(?:what is claimed is|the invention claimed is|we claim)\s*:)")
EN_CLAIMS_END = re.compile(r"(?im)^[ \t]*(?:Patentansprüche|Revendications|REFERENCES CITED.*)[ \t]*$")
CLAIM_START = re.compile(
    r"(?im)(?:^[^\S\n]*|[.;][^\S\n]+)(?:claim\s+|权\s*利\s*要\s*求\s*)?"
    r"(\d{1,3})[^\S\n]*[.．、:：]\s*(?:\d{1,2}[^\S\n]*\n\s*)?"
    r"(?=(?:(?:the|an|a)\s*)?(?:compound|composition|method|pharmaceutical|combination)\b|use\b"
    r"|根\s*据|如?权利要求\s*\d|一种|式[（(]|通式|如下所示|药物组合物|化合物|治疗.{0,12}(?:方法|用途))"
)
EN_PARENT = re.compile(
    r"^(?:(?:the|an|a)\s*)?compound(?:\s*for\s*use)?\s*"
    r"(?:according(?:\s*to)?|of|to|in accordance (?:with|to)|as claimed in)\s*"
    r"(?:(?:any(?:\s*one)?|either)\s*of\s*(?:the\s*)?)?claims?\s*\d+", re.I
)
CN_PARENT = re.compile(r"^(?:根据|如)?权利要求[\d]+(?:(?!用途|药物组合物).){0,75}?化合物")
FIGURE_GAP = re.compile(r"\bwherein\s+(?:is|are)\b|\bselected from the group consisting of:\s*$", re.I)
PREVIEW_LIMIT = 3


def normal_text(text):
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans("。；，‑–−", ".;,---"))
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return re.sub(r"\b([RLXW][A-Za-z]?)\s+(\d+)\b", r"\1\2", " ".join(text.split()))


def interpret(guidance):
    text = normal_text(guidance)
    bindings = list(BINDING.finditer(text))
    if len(bindings) == 1 and not QUALIFIER.search(text):
        binding = bindings[0]
        value = GUIDED_VALUE.match(text, binding.end())
        if value and not re.match(r"\s*(?:[,;]\s*)?(?:或|、|和/或|or\b|and/or\b)", text[value.end():], re.I):
            site, option = binding["site"].upper(), VALUE_KEYS[value["value"].lower()]
            expression = (
                rf"(?<![A-Za-z0-9]){re.escape(site)}\s*(?:is\b|=|为|是)\s*-?\s*"
                rf"(?:{alternatives(VALUES[option])})\s*-?\s*{VALUE_END}"
            )
            return "exact", f"化合物从属项，参考专利中的 {site} 明确限定为 {option}", re.compile(expression, re.I)
    if bindings or QUALIFIER.search(text):
        return "clarify", "请明确一个参考位点和一个取值，例如「找 X1 固定成 N 的从属项」。", None
    if re.search(r"芳环碳位|(?:芳环|吲哚).{0,8}碳(?:上|位|原子)", text) and re.search(r"烷基|甲基", text):
        value = "甲基" if "甲基" in text and "烷基" not in text else "烷基或甲基"
        return "carbon", f"化合物从属项，芳环碳位的取代基明确限定为{value}", value
    for name, pattern, terms in TOPICS:
        if re.search(pattern, text, re.I):
            return "analogy", f"参考写法：{name}", terms
    return "clarify", "请具体说明要限制的位点和取值，或要参考的结构写法。", None


def carbon_match(text, value):
    site = re.search(
        r"\bsubstituent is (R\d+) and is attached to a carbon\s*atom of the (?:indole|aryl|aromatic)\b",
        text, re.I,
    )
    if site:
        allowed = r"(?:C[\d., -]*\s*alkyl|methyl)" if value == "烷基或甲基" else "methyl"
        return re.search(rf"\b{site[1]}\s+is\s+{allowed}\s*{VALUE_END}", text, re.I)
    return None


def claim_pages(rows):
    """Recover claim boundaries within cached page text, retaining the original page anchors."""
    pages = []
    for page, segments in groupby(rows, key=lambda row: row["page"]):
        parts = list(segments)
        text = "\n".join(row["excerpt"] for row in parts)
        pages.append((page, text, parts[0]))

    cn_scope = next(((page, page + int(header[1]) - 1) for page, text, _ in pages
                     if (header := CN_CLAIM_PAGES.search(text))), None)
    en_start = next(((page, header.end()) for page, text, _ in pages if (header := EN_CLAIMS.search(text))), None)
    # Older imports may lack a printed claims heading. Restrict those documents to
    # pages where we can find a claim opening in the indexed text.
    last_claim = None
    for page, text, info in pages:
        if cn_scope and not cn_scope[0] <= page <= cn_scope[1]:
            continue
        if en_start:
            if page < en_start[0]:
                continue
            if page == en_start[0]:
                text = text[en_start[1]:]
        end = EN_CLAIMS_END.search(text)
        if end:
            text = text[:end.start()]
        headings = list(CLAIM_START.finditer(text))
        if not (cn_scope or en_start or headings):
            last_claim = None
            continue
        start = 0
        for heading in headings:
            if last_claim and last_claim[1]:
                snippet = normal_text(text[start:heading.start(1)])
                if snippet:
                    yield info, last_claim[0], snippet
            lead = normal_text(text[heading.end():heading.end() + 240])
            last_claim = (int(heading[1]), bool(EN_PARENT.match(lead) or CN_PARENT.match(lead)))
            start = heading.start(1)
        if last_claim and last_claim[1] and (snippet := normal_text(text[start:])):
            yield info, last_claim[0], snippet
        if end:
            break


def claim_parts(db, project):
    rows = db.execute("""
        SELECT e.document_id,e.page,e.excerpt,e.text_source,d.title,d.sha256
        FROM documents d JOIN evidence e ON e.document_id=d.id
        JOIN projects p ON p.id=d.project_id AND p.deleted_at IS NULL
        WHERE (d.project_id=? OR d.shared=1) AND d.kind='case' AND d.status='ready'
          AND e.superseded=0 AND e.text_source IN ('pdf','ocr','llm_ocr','embedded_ocr')
        ORDER BY (d.project_id=?) DESC,d.rowid DESC,e.page,e.rowid
    """, (project, project))
    for _, document in groupby(rows, key=lambda row: row["document_id"]):
        yield from claim_pages(document)


def reference(info, number, excerpt):
    return {"id": f"{info['document_id']}:{number}:{info['page']}", "document_id": info["document_id"],
            "title": info["title"], "label": f"权利要求 {number}", "kind": "case",
            "page": info["page"], "excerpt": excerpt, "text_source": info["text_source"]}


def exact_matches(parts, mode, rule):
    seen = set()
    results = []
    for info, number, text in parts:
        key = (info["sha256"], number)
        if key in seen:
            continue
        match = rule.search(text) if mode == "exact" else carbon_match(text, rule)
        if not match:
            continue
        offset = max(0, match.start() - 100)
        if offset:
            # Prefer cutting at a word boundary for the English excerpt.
            gap = text.find(" ", offset, match.start())
            offset = gap + 1 if gap >= 0 else offset
        excerpt = ("…" if offset else "") + text[offset:match.end() + 100]
        results.append(reference(info, number, excerpt))
        seen.add(key)
        if len(results) == PREVIEW_LIMIT:
            break
    return results


def keyword_matches(parts, terms):
    windows = []
    figures = []
    term_sets = [tokens(term) for term in terms]
    phrases = " OR ".join('"' + " ".join(term) + '"' for term in term_sets if term)
    spelling = re.compile(alternatives(terms), re.I)
    for info, number, text in parts:
        if FIGURE_GAP.search(text):
            figures.append(reference(info, number, text[:220]))
        # Score passages around a matching phrase and keep the page of that phrase.
        for match in spelling.finditer(text):
            excerpt = text[max(0, match.start() - 100):match.end() + 220]
            windows.append((info, number, excerpt))
    if not windows:
        return [], []
    with sqlite3.connect(":memory:") as index:
        index.execute("CREATE VIRTUAL TABLE passages USING fts5(terms)")
        index.executemany("INSERT INTO passages VALUES (?)",
                          ((" ".join(tokens(excerpt)),) for _, _, excerpt in windows))
        ranked = index.execute("SELECT rowid FROM passages WHERE passages MATCH ? ORDER BY bm25(passages),rowid",
                               (phrases,))
        seen = set()
        results = []
        for rowid, in ranked:
            info, number, excerpt = windows[rowid - 1]
            key = (info["sha256"], number)
            if key not in seen:
                results.append(reference(info, number, excerpt))
                seen.add(key)
                if len(results) == PREVIEW_LIMIT:
                    break
    matching_docs = {item["document_id"] for item in results}
    return results, [item for item in figures if item["document_id"] in matching_docs][:PREVIEW_LIMIT]


def guided_preview(db, project, guidance):
    mode, interpretation, rule = interpret(guidance)
    result = {"mode": mode, "interpretation": interpretation, "matches": [], "figure_review": []}
    if mode in ("exact", "carbon"):
        matches = exact_matches(claim_parts(db, project), mode, rule)
        return {**result, "matches": matches}
    if mode == "analogy":
        matches, figures = keyword_matches(claim_parts(db, project), rule)
        return {**result, "matches": matches, "figure_review": figures}
    return result
