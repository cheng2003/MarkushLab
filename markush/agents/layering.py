"""Model transport and structured output parsing for layered reviews."""

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from fastapi import HTTPException
from pydantic import ValidationError

from markush import contracts as c
from markush.claims.review_policy import InvalidReview, MAX_DEFINITIONS, ReviewConflict
from .model_policy import check_delivery
from .providers import layering_models, workbuddy_sdk
from .providers.deepseek_layering import (
    FLASH as FLASH,
    approved_documents,
    ask_deepseek,
    available as deepseek_available,
    generate as generate_deepseek_layering,
    select_case_excerpt,
)
from .providers.managed_agents import (
    WorkBuddyAPIError,
    available as workbuddy_api_available,
    request_suggestions,
)

# DeepSeek currently reports transport failures as HTTP errors. Keep this detail
# at the provider boundary; the service has a narrower retry policy for vision.
UPPER_FAILURES = (WorkBuddyAPIError, workbuddy_sdk.WorkBuddySDKError, HTTPException, ReviewConflict)
SDK_FAILURE = workbuddy_sdk.WorkBuddySDKError
UPPER_SDK_TIMEOUT = workbuddy_sdk.DEFAULT_TIMEOUT


def resolve_layering_model(provider, requested):
    """Only the WorkBuddy SDK route can switch models; the other routes pin their model."""
    if provider != "workbuddy_sdk":
        if requested:
            raise InvalidReview("当前分层接口的模型由 WorkBuddy Agent 或 DeepSeek 固定配置，不能切换。")
        return None
    model = requested or layering_models.configured_default()
    if not layering_models.allowed(model):
        raise InvalidReview("请选择工作台列出的 WorkBuddy 模型。")
    return model


@dataclass(frozen=True)
class LayeringGateway:
    """Bind per-request transports. No global registry or persistent model session."""

    workbuddy_api_available: Callable = workbuddy_api_available
    request_suggestions: Callable = request_suggestions
    approved_documents: Callable = approved_documents
    deepseek_available: Callable = deepseek_available
    ask_deepseek: Callable = ask_deepseek
    generate_deepseek_layering: Callable = generate_deepseek_layering
    select_case_excerpt: Callable = select_case_excerpt

    def layering_provider(self, data_root=None):
        if self.workbuddy_api_available(data_root):
            return "workbuddy_api"
        if workbuddy_sdk.available():
            return "workbuddy_sdk"
        return "deepseek"

    def suggest(self, provider, prompt, root, model):
        if provider == "workbuddy_api":
            return self.request_suggestions(prompt, root)["suggestions"]
        output, _ = workbuddy_sdk.complete(prompt, model=model, priority=workbuddy_sdk.PRIORITY_INTERACTIVE)
        parsed = workbuddy_sdk.parse_json(output)
        suggestions = parsed.get("suggestions") if isinstance(parsed, dict) else None
        if not isinstance(suggestions, list) or not suggestions:
            raise workbuddy_sdk.WorkBuddySDKError("WorkBuddy 未返回有效的 suggestions 数组。")
        return suggestions

    def upper_model_response(self, provider, prompt, store, model, images, *, on_wait=None, before_send=None, deadline=None):
        if before_send and not before_send():
            raise ReviewConflict("本次分层授权已失效。")
        guard = {"before_send": before_send} if before_send else {}
        if provider == "workbuddy_api":
            # Only the managed transport parses text. Injected gateways already
            # return structured suggestions under the original two-argument API.
            if self.request_suggestions is request_suggestions:
                guard["allow_guidance"] = True
            response = self.request_suggestions(prompt, store.root, **guard)
        elif provider == "workbuddy_sdk":
            if deadline is None:
                deadline = monotonic() + UPPER_SDK_TIMEOUT
            arguments = {"images": images} if images else {}
            candidates = layering_models.fallback_chain(model, vision=bool(images))
            response = None
            last_error = None
            for candidate in candidates:
                check_delivery()
                try:
                    output, _ = workbuddy_sdk.complete(
                        prompt,
                        model=candidate,
                        deadline=deadline,
                        priority=workbuddy_sdk.PRIORITY_INTERACTIVE,
                        on_wait=on_wait,
                        **guard,
                        **arguments,
                    )
                    response = workbuddy_sdk.parse_json(output)
                    break
                except workbuddy_sdk.WorkBuddySDKError as exc:
                    last_error = exc
                    continue
            if response is None and last_error is not None:
                raise last_error
        else:
            response = self.ask_deepseek(prompt, max_tokens=2400, **guard)
        choices = []
        items = response.get("suggestions") if isinstance(response, dict) else None
        if isinstance(items, list):
            for item in items[:MAX_DEFINITIONS]:
                try:
                    choices.append(c.UpperLayeringChoice.model_validate(item))
                except ValidationError:
                    continue
        raw_guidance = response.get("patent_guidance") if isinstance(response, dict) else None
        return choices, raw_guidance
