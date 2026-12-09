"""Models exposed by the WorkBuddy account used for layered drafting.

Captured from the CodeBuddy SDK model list on 2026-11-24. `hy3` also appears in that
list but two smoke calls failed, so it is left out until it can be verified; `hy3-x`
works. Update this table when the account's WorkBuddy model catalog changes; the
workbench only accepts these ids.
"""

import os

DEFAULT_MODEL = "deepseek-v4.1-flash"
VISION_MODEL = "deepseek-v4.1-flash"
VISION_MODELS = ("deepseek-v4.1-flash", "minimax-m3-pay", "glm-5v-turbo")
VISION_FALLBACKS = ("deepseek-v4.1-flash", "minimax-m3-pay")
TEXT_FALLBACKS = ("deepseek-v4.1-flash", "minimax-m3-pay", "deepseek-v4-pro")

MODELS = (
    ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash", "DeepSeek"),
    ("deepseek-v4-pro", "DeepSeek V4 Pro", "DeepSeek"),
    ("hy4-preview", "Hy4 Preview", "腾讯混元"),
    ("hy3-x", "Hy3 X", "腾讯混元"),
    ("glm-5.3", "GLM-5.3", "GLM"),
    ("glm-5.3-flash", "GLM-5.3 Flash", "GLM"),
    ("glm-5.3-flashx", "GLM-5.3 FlashX", "GLM"),
    ("glm-5.2", "GLM-5.2", "GLM"),
    ("glm-5.1", "GLM-5.1", "GLM"),
    ("glm-5v-turbo", "GLM-5V Turbo", "GLM"),
    ("kimi-k3-2", "Kimi K3", "Kimi"),
    ("kimi-k2.8-preview", "Kimi K2.8 Preview", "Kimi"),
    ("kimi-k2.7", "Kimi K2.7 Code", "Kimi"),
    ("kimi-k2.6", "Kimi K2.6", "Kimi"),
    ("minimax-m3-pay", "MiniMax M3", "MiniMax"),
    ("minimax-m2.7", "MiniMax M2.7", "MiniMax"),
)


def options():
    return [{"id": model, "name": name, "vendor": vendor} for model, name, vendor in MODELS]


def allowed(model):
    return any(model == identifier for identifier, _, _ in MODELS)


def label(model):
    return next((name for identifier, name, _ in MODELS if identifier == model), model)


def configured_default(*, vision=False):
    raw = os.environ.get("MARKUSH_LAYERING_MODEL", "").strip()
    if raw and allowed(raw) and (not vision or raw in VISION_MODELS):
        return raw
    return VISION_MODEL if vision else DEFAULT_MODEL


def fallback_chain(primary, *, vision=False):
    candidates = VISION_FALLBACKS if vision else TEXT_FALLBACKS
    ordered = [primary] if primary else []
    for candidate in candidates:
        if candidate not in ordered:
            ordered.append(candidate)
    return ordered
