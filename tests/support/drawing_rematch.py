"""Shared drawing rematch fixtures and assertions."""
from markush.substituents.drawing.scratch import job_payload
from markush.substituents.drawing.catalog import catalog, drawing_context


def retry(formula, rows, groups, *, locked=(), history=None, pins=None):
    previous = dict(groups=groups, claims=[{}], scope="finite")
    context = drawing_context(previous, [{"id": k} for k in locked], history or {})
    payload = job_payload(formula, "head", False, "digest", rows, context, previous=previous, pins=pins)
    return catalog(payload)
