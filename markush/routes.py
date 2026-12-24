"""HTTP assembly and compatibility imports for existing Python clients."""
from time import monotonic
from markush.exports.chemdraw import EditableFigures, word_available
from markush.exports.drafts import draft_docx
from markush.exports.delivery import render_word, word_attachment
from markush.revisions.commit import Stage1Commits
from markush.agents.providers.managed_agents import available as workbuddy_api_available
from markush.revisions.assessments import Stage1Assessments
from markush.projects.access import (
    missing, access, scoped, evidence_rows, layering_enabled_for, require_layering_access, _ACTIONS,
    action_access,
)
from markush.revisions.queries import (
    job_view, _formula_job_view, _cached_stage1_preview, validation_summary, grouping_check,
    group_has_variables, revision_scheme, stage1_scheme_tracks, grouped_stage1_reference,
    version_view, check_review_text, revision_comparison, review_note,
)
from markush.api.formulas.edits import update_group_fragment_references


def checked_draft_docx(*args, chemdraw=False, image_fallback=False, **kwargs):
    return render_word(draft_docx, *args, chemdraw=chemdraw, image_fallback=image_fallback,
                       available=word_available, figure_factory=EditableFigures, **kwargs)


def install_routes(api, store, worker, current):
    from markush.projects.feedback import install_feedback
    from markush.claims.layering import install_layering
    from markush.documents.handlers import install_materials
    from markush.claims.prior_art import install_prior_art
    from markush.claims.layer_review import install_review as install_layer_review
    from markush.api.projects import install_projects
    from markush.api.batches import install_batches
    from markush.api.revisions import install_revisions
    from markush.api.delivery import install_delivery
    from markush.agents.chain_advisor import LocalTrialCache
    from markush.api.formulas.drawing import drawing_router
    from markush.api.formulas.edits import Stage1Edits, edit_router
    from markush.api.formulas.schemes import editable_stage1_rules, formula_router, total_formula_job
    from markush.api.formulas.linked import linked_router
    from markush.projects.navigation import install_workspace
    from markush.api.design_comparison import install_compare
    from markush.substituents.review.cut_preview import install_cuts
    from markush.substituents.review.handlers import install_review as install_variable_review
    from markush.substituents.review.assignments import install_assignments
    from markush.api.formula_merge import install_merge
    from markush.claims.manuscript import install_manuscript

    assessments = Stage1Assessments()
    local_trials = LocalTrialCache()

    install_feedback(api, store, current)
    install_materials(api, store, worker, current)
    install_layer_review(api, store, worker, current)
    install_layering(api, store, current)
    install_prior_art(api, store, current)

    install_projects(api, store, current, lambda root: workbuddy_api_available(root))
    install_workspace(api, store, worker, current, access, scoped, job_view, layering_enabled_for)
    install_compare(api, store, current, access, scoped)

    install_batches(api, store, worker, current)

    # Both the typed editor and the complete rules form commit the exact server-side plan.
    commits = Stage1Commits(store, worker, access, scoped, editable_stage1_rules, total_formula_job,
                            evidence_rows, lambda: monotonic())
    edits = Stage1Edits(store, assessments, commits)
    install_revisions(api, store, worker, current, assessments, edits)
    install_cuts(api, edits, current)
    install_variable_review(api, edits, current, access, scoped, word_attachment)
    install_assignments(api, edits, current)
    install_merge(api, edits, current)
    working_copy = install_manuscript(api, edits, current, access, scoped, word_attachment)
    api.include_router(formula_router(store, worker, current, assessments, checked_draft_docx))
    api.include_router(edit_router(edits, current))
    api.include_router(linked_router(edits, current, local_trials))
    api.include_router(drawing_router(edits, worker, current, local_trials))

    install_delivery(api, store, worker, current, assessments, working_copy, checked_draft_docx)
