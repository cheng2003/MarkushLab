import re
import unicodedata


PDF_TEXT_VERSION = 5
FOLIO = re.compile(
    r"(?:[\d\s/]+(?:页)?|(?:CN|US|WO|EP)\s*[\d\s/,.-]+\s*[A-Z]\d*|"
    r"(?:权\s*利\s*要\s*求\s*书|说\s*明\s*书(?:\s*附\s*图)?)(?:\s*[\d/]+\s*页)?)",
    re.I,
)
HAN_SPACES = re.compile(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])")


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
