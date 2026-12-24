import re
import unicodedata


PDF_TEXT_VERSION = 6
FOLIO = re.compile(
    r"(?:[\d\s/]+(?:页)?|(?:CN|US|WO|EP)\s*[\d\s/,.-]+\s*[A-Z]\d*|"
    r"(?:权\s*利\s*要\s*求\s*书|说\s*明\s*书(?:\s*附\s*图)?)(?:\s*[\d/]+\s*页)?)",
    re.I,
)
HAN_SPACES = re.compile(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])")
LATIN1_MOJIBAKE = re.compile(r"(?:Ã[\x80-\xbf]|Â[\x80-\xbf]|ä[\x80-\xbf]{2}|å[\x80-\xbf]{2}|æ[\x80-\xbf]{2}|ç[\x80-\xbf]{2})")
ASCII_WORD = re.compile(r"[A-Za-z]{2,}")
VOWEL = re.compile(r"[AEIOUYaeiouy]")
CHEM_TOKEN = re.compile(
    r"^(?:Cl|Br|CF|CH|NH|OH|SH|CN|Ph|Me|Et|Pr|Bu|Ac|Bn|Boc|Cbz|Fmoc|Ts|Ms|Tf|THF|DMF|DCM|DMSO|"
    r"HPLC|NMR|ESI|LCMS|MS|Hz|MHz|mmol|mg|mL|eq|rt|hr|hrs|min|wt|ppm|aq|sat|conc|dd|dt|td|br|nd|vs|cf|No|Dr|St|Ltd|Inc|Corp|US|WO|EP|CN|JP|KR)$",
    re.I,
)
CJK_FULLWIDTH_PUNCT = re.compile(r"[，。．；：（）【】《》、]")
STRAY_CJK_IN_ASCII = re.compile(r"[A-Za-z0-9][ \t]*[\u3400-\u9fff][ \t]*[A-Za-z0-9]|[A-Za-z][ \t]+[\u3400-\u9fff]{1,2}[ \t]+[A-Za-z]")
INLINE_STRUCTURE_GAP = re.compile(
    r"(?:、[ \t]*){2,}、|选自[ \t]*、[ \t]*(?:、|或)|"
    r"\bselected\s+from(?:\s+the\s+group\s+consisting\s+of)?\s*:\s*(?:[,;.\s]*\n){2,}",
    re.I,
)
OCR_DEFECT_PATTERNS = (
    re.compile(r"\[无法辨认\]"),
    re.compile(r"凵\s*\d|权利要求\s*[^\d\s一二三四五六七八九十]"),
    re.compile(r"\bclaims?\s+\d+[a-z]\d+\b", re.I),
    re.compile(r"(?<![A-Za-z])C[Il]\s*[-–—]\s*\d"),
    re.compile(r"(?<![A-Za-z0-9])C(?:[ \t]*[,._]){2,}[ \t]*(?=\d|alk|[a-z]alk)", re.I),
    re.compile(r"C\s*[\u3400-\u9fff]\s*\d+\s*烷"),
    re.compile(r"式\s*[（(]\s*1\s*[·.]\s*\d*[A-Za-z]"),
    re.compile(r"—-\(\)R|R[\"'”]{2}"),
    re.compile(r"\b0\s+0\d+\s*mg\b", re.I),
)


VISION_PLACEHOLDER = re.compile(r"\[(?:多个)?(?:环)?结构式\]|\[式[^\]\n]{1,16}\]")
OCR_NOISE_GLYPHS = re.compile(r"[《》@№$£¥丨丶丿乛凵冖亠丷巛卩÷]|(?:^|\s)N(?:\s+N){2,}")


def _script_counts(text):
    cleaned = VISION_PLACEHOLDER.sub("", text)
    han = sum("\u3400" <= c <= "\u9fff" for c in cleaned)
    ascii_letters = sum(("A" <= c <= "Z") or ("a" <= c <= "z") for c in cleaned)
    return han, ascii_letters


def is_mojibake(body):
    """Detect CMap-shifted gibberish and UTF-8-as-Latin-1 mojibake."""
    if len(LATIN1_MOJIBAKE.findall(body)) >= 3:
        return True
    non_space = [c for c in body if not c.isspace()]
    if len(non_space) < 40:
        return False
    latin1_ext = sum(0x00C0 <= ord(c) <= 0x00FF for c in non_space)
    if latin1_ext >= 6 and latin1_ext / len(non_space) > 0.15:
        return True
    han, ascii_letters = _script_counts(body)
    alnum = han + ascii_letters + sum(c.isdigit() for c in non_space)
    if len(non_space) >= 80 and alnum / len(non_space) < 0.35:
        return True
    if han < 5 and ascii_letters >= 40:
        words = ASCII_WORD.findall(body)
        if words:
            plausible = sum(len(w) for w in words if VOWEL.search(w) or CHEM_TOKEN.match(w))
            total = sum(len(w) for w in words)
            if total >= 40 and plausible / total < 0.35:
                return True
    return False


def looks_like_wrong_language_ocr(text, recognized_language=None):
    """Detect English pages misread by Chinese OCR (or vice versa)."""
    if not text:
        return False
    han, ascii_letters = _script_counts(text)
    lang = (recognized_language or "").lower().split("-", 1)[0]
    english_dominant = ascii_letters >= 40 and han / (ascii_letters + han) < 0.15
    if english_dominant:
        if lang == "zh":
            return True
        if len(CJK_FULLWIDTH_PUNCT.findall(text)) >= 2:
            return True
        if STRAY_CJK_IN_ASCII.search(text):
            return True
    if lang == "en" and han >= 20:
        return True
    return False


def looks_like_noisy_ocr(text):
    """Reject severe OCR gibberish produced by scanning dense chemical structure tables."""
    if not text:
        return False
    non_space = sum(not c.isspace() for c in text)
    if non_space < 80:
        return False
    hits = len(OCR_NOISE_GLYPHS.findall(text))
    tokens = text.split()
    short_ratio = sum(len(t) <= 2 for t in tokens) / max(1, len(tokens))
    return hits >= 10 and hits / non_space >= 0.015 and short_ratio >= 0.50


def ocr_defect_count(text):
    return sum(1 for pattern in OCR_DEFECT_PATTERNS for _ in pattern.finditer(text))


def ocr_needs_vision_review(text):
    """Flag OCR pages that contain likely chemical/variable misreads worth Vision LLM transcription."""
    if not text:
        return True
    if looks_like_wrong_language_ocr(text):
        return True
    if ocr_defect_count(text):
        return True
    han, ascii_letters = _script_counts(text)
    if ascii_letters >= 60 and 1 <= han <= 15:
        return True
    return False


def has_inline_structure_gaps(text):
    """Detect native PDF text where inline chemical structure drawings were dropped."""
    return bool(text and INLINE_STRUCTURE_GAP.search(text))


def usable_body(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    body = "\n".join(line for line in lines if not FOLIO.fullmatch(line))
    if not body:
        return ""
    malformed = sum(c == "\ufffd" or unicodedata.category(c) in {"Co", "Cs"}
                    or (unicodedata.category(c) == "Cc" and not c.isspace()) for c in body)
    malformed += len(re.findall(r"\(cid:\d+\)", body, flags=re.I))
    if malformed >= 2 or (malformed and malformed / len(body) > .03):
        return ""
    if is_mojibake(body):
        return ""
    return HAN_SPACES.sub("", body)


def text_language(text):
    han = sum("\u3400" <= char <= "\u9fff" for char in text)
    if han >= 30:
        return "zh-Hans"
    if han < 10 and len(re.findall(r"[A-Za-z]{3,}", text)) >= 20:
        return "en-US"
    return None


def graphics_and_hidden_text(page):
    """Inspect drawing commands without decoding the embedded page images."""
    contents = page.get_contents()
    if contents is None:
        return False, False
    hidden = any(op == b"Tr" and args and args[0] == 3 for args, op in contents.operations)
    drawings = sum(op in (b"l", b"c", b"v", b"y") for _, op in contents.operations)
    resources = page.get("/Resources", {}).get_object() if page.get("/Resources") else {}
    xobjects = resources.get("/XObject")
    graphics = bool(xobjects and len(xobjects.get_object())) or drawings >= 12
    return graphics, hidden
