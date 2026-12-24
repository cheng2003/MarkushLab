"""Selective Vision LLM transcription for scanned patent claims and garbled OCR pages."""

from concurrent.futures import ThreadPoolExecutor
import os
import re

from markush.agents.providers import workbuddy_sdk
from .ocr import render_pages
from .pdf_quality import ocr_defect_count, ocr_needs_vision_review, usable_body


DEFAULT_VISION_MODEL = "deepseek-v4.1-flash"
FALLBACK_VISION_MODEL = "minimax-m3-pay"
MAX_AUTO_PAGES = 16
MAX_MANUAL_PAGES = 24
VISION_LONG_EDGE = 1800

CLAIM_SIGNAL = re.compile(
    r"(?im)(?:^|\n)\s*(?:权\s*利\s*要\s*求\s*书?|claims?\b|what\s+is\s+claimed|we\s+claim|"
    r"(?:权\s*利\s*要\s*求\s*|claim\s*)?\d{1,3}[.．、:：]\s*(?:"
    r"一种|根据|如?权利要求\s*\d|式\s*[（(]|通式|药物组合物|化合物|"
    r"a\b|an\b|the\b|compound\b))",
)

TRANSCRIBE_SYSTEM = (
    "You are a patent text transcription engine. "
    "Return one JSON object with keys 'text' and 'page_type'. Do not call tools."
)

TRANSCRIBE_PROMPT = (
    "请精确转写这张专利原件页面中的全部正文文字（保持原文语言，中文写中文，英文写英文，不要翻译）。\n"
    "要求：\n"
    "1. 如果是双栏排版，严格先读完左栏（从上到下），再读右栏（从上到下），不要串栏。\n"
    "2. 准确还原权利要求编号（如 1.、1-10、1-7）、数值与单位（如 0.01mg-1000mg、C1-6）以及化学变量符号（如 R1、R1a、R2、X1、L1，上下标写作普通字符即可，例如 C1-6、R1a）。\n"
    "   权利要求编号各起一行。即使一项的正文跨栏，也要读到它结束。看不清的字符用 [无法辨认] 标出，不要推断。\n"
    "3. 忽略页眉、页脚和孤立页码；如果正文行内嵌有化学结构图/通式图，在该位置写 [结构式]（带式号时写 [式I] 等），不要编造结构或省略前后的文字。\n"
    "4. 如果整页几乎全是化合物结构表或附图、没有权利要求或成段说明书文字，令 text 为空字符串且 page_type 为 figure_only。\n"
    '只输出一个 JSON 对象：{"text":"转写后的完整正文","page_type":"claim 或 description 或 figure_only"}。'
)


def enabled():
    if os.environ.get("MARKUSH_PDF_VISION", "").strip() == "0":
        return False
    return workbuddy_sdk.available()


def configured_model():
    return os.environ.get("MARKUSH_PDF_VISION_MODEL", "").strip() or DEFAULT_VISION_MODEL


def auto_page_limit():
    raw = os.environ.get("MARKUSH_PDF_VISION_MAX_PAGES", "").strip()
    if raw.isdigit():
        return max(0, min(40, int(raw)))
    return MAX_AUTO_PAGES


def select_vision_pages(
    recognized,
    failed,
    *,
    embedded_ocr_pages=(),
    inline_figure_pages=(),
    limit=None,
    claims_only=False,
):
    """Prioritize scanned claim pages, defective OCR pages, and nearby failed pages within budget."""
    budget = auto_page_limit() if limit is None else max(0, limit)
    if budget <= 0:
        return []
    claim_pages = sorted(page for page, text in recognized.items() if CLAIM_SIGNAL.search(text))
    defective_claims = sorted((page for page in claim_pages if ocr_needs_vision_review(recognized[page])),
                              key=lambda page: (-ocr_defect_count(recognized[page]), page))
    other_claims = [page for page in claim_pages if page not in defective_claims]
    defective_other = sorted(
        page for page, text in recognized.items()
        if page not in claim_pages and ocr_needs_vision_review(text)
    )
    claim_neighbors = set()
    for page in claim_pages:
        claim_neighbors.update((page - 1, page + 1))
    failed_set = set(failed) | set(embedded_ocr_pages)
    nearby_failed = sorted(page for page in failed_set if page in claim_neighbors and page not in recognized)
    # When local OCR failed completely on a wave (e.g., English scan with no local English OCR),
    # rescue tail pages first (where US/WO claims live) followed by front pages.
    rescue_failed = []
    if not recognized and failed:
        ordered_failed = sorted(dict.fromkeys(failed))
        tail = list(reversed(ordered_failed[-min(len(ordered_failed), budget):]))
        head = ordered_failed[:min(len(ordered_failed), budget)]
        rescue_failed = tail + head
    remaining_uncertain = sorted(page for page in embedded_ocr_pages if page not in recognized)
    inline_gaps = sorted(page for page in inline_figure_pages if page not in recognized)

    groups = (
        (defective_claims, other_claims, nearby_failed, rescue_failed)
        if claims_only else
        (defective_claims, other_claims, nearby_failed, defective_other, rescue_failed, remaining_uncertain, inline_gaps)
    )
    ordered = []
    seen = set()
    for group in groups:
        for page in group:
            if page not in seen:
                seen.add(page)
                ordered.append(page)
                if len(ordered) >= budget:
                    return sorted(ordered)
    return sorted(ordered)


def transcribe_page_image(page, encoded_png, *, model=None, priority=workbuddy_sdk.PRIORITY_BACKGROUND, before_send=None):
    """Transcribe one rendered patent page image using WorkBuddy multimodal completion."""
    chosen = model or configured_model()
    images = [{"label": f"专利原件第 {page} 页", "data": encoded_png}]
    models = [chosen]
    if chosen != FALLBACK_VISION_MODEL and not os.environ.get("MARKUSH_PDF_VISION_MODEL", "").strip():
        models.append(FALLBACK_VISION_MODEL)
    last_error = None
    for candidate in models:
        try:
            raw, _ = workbuddy_sdk.complete(
                TRANSCRIBE_PROMPT,
                system_prompt=TRANSCRIBE_SYSTEM,
                timeout=90,
                model=candidate,
                images=images,
                thinking="disabled",
                priority=priority, before_send=before_send,
            )
            payload = workbuddy_sdk.parse_json(raw)
            if not isinstance(payload, dict):
                continue
            page_type = str(payload.get("page_type") or "").strip().lower()
            text = str(payload.get("text") or "").strip()
            if page_type == "figure_only" and not text:
                return "", page_type
            cleaned = usable_body(text.replace("\x00", ""))
            if cleaned and sum(ch.isalnum() or ("\u3400" <= ch <= "\u9fff") for ch in cleaned) >= 20:
                return cleaned, page_type or "description"
            return "", page_type or "figure_only"
        except workbuddy_sdk.WorkBuddySDKError as exc:
            last_error = exc
            continue
    if last_error:
        raise last_error
    return "", "figure_only"


def transcribe_pages(path, pages, progress, stop, *, model=None, priority=workbuddy_sdk.PRIORITY_BACKGROUND, before_send=None):
    """Render and transcribe a bounded list of patent pages with Vision LLM."""
    selected = sorted(dict.fromkeys(int(p) for p in pages if int(p) >= 1))
    if not selected or not enabled():
        return {}, []
    recognized = {}
    failed = []
    batch_size = 4
    done = 0
    for start in range(0, len(selected), batch_size):
        if stop.is_set():
            raise InterruptedError
        batch = selected[start:start + batch_size]
        pictures = render_pages(path, batch, long_edge=VISION_LONG_EDGE)
        targets = [(page, pictures[page]) for page in batch if page in pictures]
        for page in batch:
            if page not in pictures:
                failed.append(page)

        def run_one(item):
            page, png = item
            if stop.is_set() or (before_send and not before_send()):
                return page, None, True
            try:
                text, _ = transcribe_page_image(page, png, model=model, priority=priority, before_send=before_send)
                return page, text, False
            except workbuddy_sdk.WorkBuddySDKError:
                return page, None, True

        if len(targets) > 1:
            with ThreadPoolExecutor(max_workers=min(2, len(targets))) as pool:
                results = list(pool.map(run_one, targets))
        else:
            results = [run_one(item) for item in targets]

        if stop.is_set():
            raise InterruptedError
        for page, text, errored in results:
            if errored:
                failed.append(page)
            elif text:
                recognized[page] = text
        done += len(batch)
        progress(f"AI 精读原页 {done}/{len(selected)} 页")
    return recognized, sorted(set(failed))
