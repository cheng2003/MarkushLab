"""HTTP bindings and the original Python entry points for review clients."""
from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from markush import contracts as c
from markush.agents import layering as models
from markush.agents.layering import (
    FLASH, WorkBuddyAPIError, approved_documents, ask_deepseek, deepseek_available,
    generate_deepseek_layering, layering_models, request_suggestions, select_case_excerpt,
    workbuddy_api_available, workbuddy_sdk,
)
from markush.jobs.models import UPPER_LAYERING_JOB
from markush.projects.access import evidence_rows, require_layering_access
from . import review_opinions as decisions
from . import review_packets as packets
from . import upper_service
from .review_packets import site_values
from .review_policy import (
    InvalidReview, ReviewConflict, ReviewUnavailable, fallback_explanation, plan_has_changes,
    tag_model, upper_prompt, validate_patent_guidance,
)
from .upper_service import auto_support_ids

# markush.review is a module alias. Retain both the original helpers and provider hooks.
__all__ = [
    "FLASH", "WorkBuddyAPIError", "approved_documents", "ask_deepseek", "deepseek_available",
    "generate_deepseek_layering", "layering_models", "request_suggestions", "select_case_excerpt",
    "workbuddy_api_available", "workbuddy_sdk", "site_values", "fallback_explanation",
    "plan_has_changes", "tag_model", "upper_prompt", "validate_patent_guidance", "auto_support_ids",
    "auto_evidence_ids", "evidence_rows", "layering_provider", "resolve_layering_model", "upper_model_response",
    "upper_model_choices", "validate_layering_adoption", "execute_upper_layering", "install_review",
]


def _gateway():
    # Resolve the original public hooks per request, including queued jobs.
    return models.LayeringGateway(
        workbuddy_api_available=workbuddy_api_available, request_suggestions=request_suggestions,
        approved_documents=approved_documents, deepseek_available=deepseek_available,
        ask_deepseek=ask_deepseek, generate_deepseek_layering=generate_deepseek_layering,
        select_case_excerpt=select_case_excerpt,
    )


def _http(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except InvalidReview as error:
        raise HTTPException(400, str(error)) from None
    except ReviewConflict as error:
        raise HTTPException(409, str(error)) from None
    except ReviewUnavailable as error:
        raise HTTPException(502, str(error)) from None


def auto_evidence_ids(db, project, rules, case_limit=2, support_limit=2):
    return packets.auto_evidence_ids(db, project, rules, case_limit, support_limit, models=_gateway())


def layering_provider(data_root=None):
    return _gateway().layering_provider(data_root)


def resolve_layering_model(provider, requested):
    return _http(models.resolve_layering_model, provider, requested)


def upper_model_response(provider, prompt, store, model, images, *, on_wait=None, before_send=None):
    return _http(_gateway().upper_model_response, provider, prompt, store, model, images,
                 on_wait=on_wait, before_send=before_send)


def upper_model_choices(provider, prompt, store, model, images, *, on_wait=None):
    choices, _ = upper_model_response(provider, prompt, store, model, images, on_wait=on_wait)
    return choices


def validate_layering_adoption(db, project, packet, opinion, applied):
    return _http(decisions.validate_layering_adoption, db, project, packet, opinion, applied)


def _validate_upper_request(store, project, revision_id, user, requested_model=None):
    return _http(upper_service.validate_upper_request, _gateway(), store, project, revision_id, user, requested_model)


def execute_upper_layering(store, project, revision_id, user, *, model=None, progress=None, before_send=None):
    return _http(upper_service.execute_upper_layering, store, project, revision_id, user, model=model,
                 progress=progress, before_send=before_send, models=_gateway())


def install_review(api, store, worker, current):
    worker.layering_gateway = _gateway

    @api.post("/api/projects/{project}/layering/upper", status_code=201)
    def upper_layering(project: str, body: c.UpperLayeringIn, background: bool = False, user=Depends(current)):
        require_layering_access(user)
        if not background:
            return execute_upper_layering(store, project, body.revision_id, user, model=body.model)
        result, queued = _http(upper_service.queue_upper_layering, store, project, body, user,
                               models=_gateway(), job_kind=UPPER_LAYERING_JOB)
        if queued:
            worker.assist_wake.set()
        return JSONResponse(result, status_code=202)

    @api.post("/api/projects/{project}/layering/case-preview")
    def preview_cases(project: str, body: c.CasePreviewIn, user=Depends(current)):
        return _http(packets.preview_cases, store, project, body, user, models=_gateway())

    @api.post("/api/projects/{project}/packets", status_code=201)
    def packet(project: str, body: c.PacketIn, user=Depends(current)):
        return _http(packets.packet, store, project, body, user, models=_gateway())

    @api.post("/api/projects/{project}/packets/auto", status_code=201)
    def automatic_packet(project: str, body: c.PacketIn, user=Depends(current)):
        return _http(packets.automatic_packet, store, project, body, user, models=_gateway())

    @api.post("/api/projects/{project}/opinions", status_code=201)
    def opinions(project: str, body: c.Feedback, user=Depends(current)):
        return _http(decisions.opinions, store, project, body, user)

    @api.post("/api/projects/{project}/layering/generate", status_code=201)
    def generate_layering(project: str, body: c.PacketIn, user=Depends(current)):
        return _http(packets.generate_layering, store, project, body, user, models=_gateway())

    @api.post("/api/projects/{project}/layering/auto", status_code=201)
    def auto_layering(project: str, body: c.PacketIn, user=Depends(current)):
        return _http(packets.auto_layering, store, project, body, user, models=_gateway())

    @api.patch("/api/projects/{project}/opinions/{opinion}")
    def resolve_opinion(project: str, opinion: str, body: c.Resolve, user=Depends(current)):
        return _http(decisions.resolve_opinion, store, project, opinion, body, user)

    @api.post("/api/projects/{project}/opinions/{opinion}/guidance", status_code=201)
    def publish_guidance(project: str, opinion: str, body: c.PublishGuidance, user=Depends(current)):
        return _http(decisions.publish_guidance, store, project, opinion, body, user)

    @api.delete("/api/projects/{project}/opinions/{opinion}/guidance")
    def withdraw_guidance(project: str, opinion: str, user=Depends(current)):
        return _http(decisions.withdraw_guidance, store, project, opinion, user)

    @api.get("/api/projects/{project}/audit")
    def audit_events(project: str, user=Depends(current)):
        return _http(decisions.audit_events, store, project, user)
