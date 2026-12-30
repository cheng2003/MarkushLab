from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


DesignMode = Literal["provided", "representative", "auto"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CutMap(Strict):
    smiles: str = Field(min_length=1, max_length=4000)
    mode: Literal["fragment", "segment", "formula", "source"] = "fragment"
    x_sites: int = Field(default=0, ge=0, le=12)


class Credentials(Strict):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=300)


class MailboxLogin(Strict):
    email: str = Field(min_length=3, max_length=254)


class Register(Strict):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[\w.@-]+$")
    password: str = Field(min_length=6, max_length=300)


class NewProject(Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=600)


class ProjectPreviewPermission(Strict):
    allow_anonymous: bool = Field(strict=True)
    expected_version: int = Field(strict=True, ge=0, le=9_007_199_254_740_991)


class Member(Strict):
    username: str
    role: Literal["editor", "reviewer"]


class Candidate(Strict):
    core: str = Field(min_length=1, max_length=4000)
    input_ids: list[str] | None = Field(None, min_length=1, max_length=1000)


class ScopeContinuation(Strict):
    expected_result_digest: str = Field(min_length=64, max_length=64)


PositionIndex = Annotated[int, Field(strict=True, ge=1, le=1000000000)]


class AttachmentEnd(Strict):
    site: PositionIndex
    anchor: PositionIndex
    targets: list[PositionIndex] = Field(min_length=1, max_length=256)


class PositionRule(Strict):
    basis: str = Field(min_length=64, max_length=64)
    ends: list[AttachmentEnd] = Field(min_length=1, max_length=32)
    pairs: list[Annotated[list[PositionIndex], Field(min_length=1, max_length=32)]] = Field(
        default_factory=list, max_length=512)


class AttachmentCase(Strict):
    template: str = Field(min_length=1, max_length=4000)
    rule: PositionRule
    landing: list[PositionIndex] = Field(min_length=1, max_length=32)


class Drawing(Strict):
    positions: PositionRule | None = Field(None, exclude_if=lambda v: v is None)
    expected_head: str | None
    check_cut_preference: bool = Field(False,strict=True)
    core: str = Field(min_length=1, max_length=4000)
    atom_choices: dict[str, list[Literal["CH", "C", "N", "O", "S"]]] | None = Field(None, max_length=12)


class DrawingAssist(Strict):
    expected_head: str | None
    job_id: str = Field(min_length=1, max_length=80)
    instruction: str = Field("", max_length=300)


class DrawingBatch(Strict):
    strategy: str = Field(min_length=1, max_length=80)
    ids: list[str] = Field(min_length=1, max_length=1000)


class DrawingIllustration(DrawingAssist):
    identifier: str = Field(min_length=1, max_length=4000)
    options: list[str] = Field(min_length=1, max_length=3)


class FragmentPick(Strict):
    fragment: str = Field(pattern=r"^[0-9a-f]{32}$")
    cut: str = Field(pattern=r"^[0-9a-f]{32}$")
    ids: list[str] = Field(min_length=1, max_length=1000)
    replace_previous: bool = Field(False, strict=True, exclude_if=lambda value: not value)


class DrawingScratch(DrawingAssist):
    fragment_picks: list[FragmentPick] = Field(default_factory=list, max_length=1000, exclude_if=lambda v: not v)
    fragment_redo: list[FragmentPick] = Field(default_factory=list, max_length=1000, exclude_if=lambda v: not v)
    manual_ids: list[str] = Field(default_factory=list, max_length=1000, exclude_if=lambda ids: not ids)
    suspended_manual_ids: list[str] = Field(default_factory=list, max_length=1000, exclude_if=lambda ids: not ids)
    learned_ids: list[str] = Field(default_factory=list, max_length=1000, exclude_if=lambda ids: not ids)
    batches: list[DrawingBatch] = Field(default_factory=list, max_length=1000)
    previous_token: str | None = Field(None, max_length=80)
    individual: list[tuple[str,str]] = Field(default_factory=list, max_length=1000)
    position: str = Field("", max_length=80)
    excluded_ids: list[str] = Field(default_factory=list, max_length=1000)
    undo_ids: list[str] = Field(default_factory=list, max_length=1000)


class DrawingChoice(Strict):
    family: str = Field(min_length=1, max_length=80)
    option: str = Field(min_length=1, max_length=80)
    ids: list[str] = Field(min_length=1, max_length=1000)


class DrawingPreview(DrawingAssist):
    position_pick: DrawingBatch | None = Field(None, exclude_if=lambda v: v is None)
    fragment_picks: list[FragmentPick] = Field(default_factory=list, max_length=1000, exclude_if=lambda v: not v)
    manual_ids: list[str] = Field(default_factory=list, max_length=1000, exclude_if=lambda ids: not ids)
    learned_ids: list[str] = Field(default_factory=list, max_length=1000, exclude_if=lambda ids: not ids)
    batches: list[DrawingBatch] = Field(default_factory=list, max_length=1000)
    scope_option: Literal["direct","terminal_h"] | None = None
    selections: list[DrawingChoice] = Field(default_factory=list, max_length=1000)
    excluded_ids: list[str] = Field(default_factory=list, max_length=1000)
    undo_ids: list[str] = Field(default_factory=list, max_length=1000)
    lock: bool = Field(False, strict=True)


PreferenceDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ProjectPreference(Strict):
    basis: PreferenceDigest
    sites: list[Annotated[str, Field(pattern=r"^R[1-9][0-9]{0,8}$")]] = Field(max_length=6)
    groups: list[Annotated[list[PreferenceDigest], Field(min_length=1, max_length=128)]] = Field(
        min_length=1, max_length=12
    )


class DrawingLesson(DrawingPreview):
    refine: bool = Field(False, strict=True)
    example_ids: list[str] = Field(default_factory=list, max_length=1000)
    held_ids: list[str] = Field(default_factory=list, max_length=1000)
    use_model: bool = Field(False, strict=True)
    consent: bool = Field(False, strict=True)
    coach: bool = Field(False, strict=True, exclude_if=lambda v: not v)
    project_rule: ProjectPreference | None = Field(None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def local_preference(self):
        if self.coach and (self.use_model or self.consent or self.refine):
            raise ValueError("项目规则仅可在本机核对。")
        if self.project_rule and (not self.coach or self.instruction):
            raise ValueError("复核项目规则时不能混入其他要求。")
        return self


class DrawingApply(Strict):
    expected_head: str | None
    choice: Literal["strict", "limited"] = "strict"
    preview_id: str = Field(min_length=1, max_length=80)
    confirmed: bool = Field(strict=True)


class SubDefinitionFragment(Strict):
    smiles: str = Field(min_length=1, max_length=4000)
    input_ids: list[str] = Field(default_factory=list, max_length=1000)


class SubDefinitionOption(Strict):
    value: str | None = Field(None, max_length=4000)
    values: list[str | None] | None = None
    fragments: list[SubDefinitionFragment] = Field(min_length=1, max_length=1000)


class SubDefinition(Strict):
    id: str = Field(min_length=1, max_length=64)
    group: str = Field(min_length=1, max_length=100)
    site: int = Field(ge=1, le=99)
    scaffold: str = Field(min_length=1, max_length=4000)
    figure: str = Field(min_length=1, max_length=4000)
    variables: list[str] = Field(min_length=1)
    category: dict | None = None
    category_max: int = Field(default=0, ge=0, le=6)
    options: list[SubDefinitionOption] = Field(min_length=1, max_length=1000)
    source: Literal["manual", "upper"] = "manual"
    display_mode: Literal["independent", "paired"] = "independent"
    custom_variables: list[str | None] | None = None
    parent_id: str | None = Field(None, min_length=1, max_length=64)
    parent_index: int | None = Field(None, ge=0)

    @model_validator(mode="after")
    def option_arity(self):
        if self.custom_variables is not None and len(self.custom_variables) != len(self.variables):
            raise ValueError("自定义名称数与子变量数不一致。")
        if any((len(option.values) if option.values is not None else 1) != len(self.variables) for option in self.options):
            raise ValueError("子位点取值数与变量数不一致。")
        return self


EvidenceTerm = Annotated[str, Field(min_length=1, max_length=4000)]
EvidenceTerms = Annotated[list[EvidenceTerm], Field(max_length=100)]


class PartialEvidence(Strict):
    core_snapshot: str = Field(min_length=1, max_length=4000)
    assignment_snapshot: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_terms: EvidenceTerms = Field(default_factory=list)
    raw_structure: str | None = Field(None, max_length=4000)
    fragments: EvidenceTerms = Field(default_factory=list)
    candidate_groups: list[EvidenceTerms] = Field(default_factory=list, max_length=8)
    reason: str = Field(min_length=1, max_length=600)
    candidates_truncated: bool = False
    origin_core: str | None = Field(None, min_length=1, max_length=4000)
    origin_guard: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


class AssignmentDecision(Strict):
    action: Literal["lock", "reject_history", "clear"]
    lines: list[Annotated[int, Field(strict=True, ge=1)]] = Field(min_length=1, max_length=1000)


class Group(Strict):
    attachment: AttachmentCase | None = Field(None, exclude_if=lambda v: v is None)
    name: str = Field(min_length=1, max_length=100)
    core: str = Field(min_length=1, max_length=4000)
    assignments: dict[str, list[str]] = Field(max_length=1000)
    combinations: list[list[str]] | None = Field(None, max_length=50000)
    x1: bool = False
    x_sites: int | None = Field(None, ge=1, le=12)
    atom_choices: dict[str, list[Literal["CH", "C", "N", "O", "S"]]] | None = None
    sub_definitions: list[SubDefinition] = Field(default_factory=list, max_length=40)
    partial_evidence: dict[str, PartialEvidence] = Field(default_factory=dict, max_length=1000)

    @model_validator(mode="after")
    def fragments(self):
        if self.attachment:
            from markush.formulas.variable_attachment import validate_case
            validate_case(self.model_dump())
        for combo in list(self.assignments.values()) + (self.combinations or []):
            if len(combo) > 100 or any(not part or len(part) > 4000 for part in combo):
                raise ValueError("组合或片段超出支持范围。")
        seen = {}
        for definition in self.sub_definitions:
            if definition.id in seen:
                raise ValueError("子 R 位拆分编号重复。")
            if definition.parent_id is not None or definition.parent_index is not None:
                parent = seen.get(definition.parent_id)
                if (not parent or definition.parent_index is None or definition.site != parent.site
                        or definition.parent_index >= len(parent.variables)):
                    raise ValueError("嵌套拆分未引用同一 R 位下已存在的父定义和变量。")
            seen[definition.id] = definition
        return self


class Claim(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    parent: str | None = None
    title: str = Field("", max_length=200)
    text: str = Field("", max_length=4000)
    groups: list[str] | None = Field(None, max_length=1000)
    combinations: dict[str, list[list[str]]] = Field(default_factory=dict, max_length=1000)


class FragmentEdit(Strict):
    original: str = Field(min_length=1, max_length=4000)
    replacement: str = Field(min_length=1, max_length=100000)
    format: Literal["smiles", "molfile"] = "smiles"
    group: str | None = Field(None, min_length=1, max_length=100)
    linked_site: int | None = Field(None, ge=1)
    split_id: str | None = Field(None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def target(self):
        if (self.linked_site is not None or self.split_id) and not self.group:
            raise ValueError("请指定要编辑的通式。")
        if self.linked_site is not None and self.split_id:
            raise ValueError("请指定一个片段编辑目标。")
        return self


class FragmentSplitEdit(Strict):
    original: str = Field(min_length=1, max_length=4000)
    template: str = Field(min_length=1, max_length=100000)
    format: Literal["smiles", "molfile"] = "molfile"
    group: str | None = Field(None, max_length=100)
    parent_id: str | None = Field(None, min_length=1, max_length=64)
    suggest_names: bool = False
    confirmed_names: dict[str, str] = Field(default_factory=dict, max_length=128)
    display_mode: Literal["independent", "paired"] = "independent"


class FragmentTreePreview(Strict):
    original: str = Field(min_length=1, max_length=4000)
    group: str | None = Field(None, max_length=100)
    parent_id: str | None = Field(None, min_length=1, max_length=64)


class FragmentSplitRemove(Strict):
    split_id: str = Field(min_length=1, max_length=64)
    group: str = Field(min_length=1, max_length=100)


class MolfileToSmiles(Strict):
    molfile: str = Field(min_length=1, max_length=100000)
    formula: bool = False


class CoreEdit(Strict):
    retry_saved: bool = Field(False, strict=True)
    position_strategy: Literal["after_unit_1", "after_first_ring", "before_last_unit", "two_unit_exact"] | None = None
    group: str = Field(min_length=1, max_length=100)
    replacement: str = Field(min_length=1, max_length=100000)
    format: Literal["smiles", "molfile"] = "smiles"


class PreviewTicket(Strict):
    preview_id: str = Field(min_length=1, max_length=80)


class CoreApply(PreviewTicket):
    allow_external: bool = Field(False, strict=True)
    choice: Literal["strict", "alternative", "include_unassigned"]
    confirmed: bool = Field(False, strict=True)


class LinkedRSplit(Strict):
    group: str = Field(min_length=1, max_length=100)
    retained_fragment: str | None = Field(None, min_length=1, max_length=4000)
    strategy: Literal["after_unit_1", "after_first_ring", "before_last_unit", "two_unit_exact"] | None = None
    review_cut: list[Annotated[str, Field(min_length=1, max_length=4000)]] | None = Field(
        None, min_length=2, max_length=100)
    reference_id: str | None = Field(None, min_length=1, max_length=100)
    ai_assign: bool = False
    ai_classify: bool = False
    review_exceptions: bool = False
    # Non-target rows already edited in the dialog, for full local verification only.
    local_assignments: dict[str, list[Annotated[str, Field(min_length=1, max_length=4000)]]] | None = Field(
        None, max_length=1000)
    include_repair_structures: bool = False
    instruction: str = Field("", max_length=300)
    assignments: dict[str, list[str]] | None = Field(None, max_length=1000)
    remerge: bool = False
    summary_only: bool = False


class ComparisonSettings(Strict):
    instruction: str = Field("", max_length=300)
    use_model: bool = Field(False, strict=True)
    model_mode: Literal["single", "multi"] = "multi"
    include_structures: bool = Field(False, strict=True)


class DrawingComparison(ComparisonSettings, DrawingPreview):
    propagate: bool = Field(False, strict=True)
    interpret: bool = Field(False, strict=True)
    family: str | None = Field(None, min_length=1, max_length=80)
    held_ids: list[str] = Field(default_factory=list, max_length=1000)


class ChainComparison(ComparisonSettings):
    group: str = Field(min_length=1, max_length=100)
    assignments: dict[str, list[Annotated[str, Field(min_length=1, max_length=4000)]]] | None = Field(None, max_length=1000)
    excluded_ids: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=1000)


class LinkedRRepairSave(Strict):
    group: Group
    repair_ids: list[str] = Field(min_length=1, max_length=1000)


class LinkedRClassSelection(Strict):
    job_id: str
    class_ids: list[str] | None = Field(None, min_length=1, max_length=1000)
    selected_ids: list[str] | None = Field(None, min_length=1, max_length=1000)


class FormulaRefinement(Strict):
    confirmed: bool = Field(strict=True)
    instruction: str = Field("", max_length=300)


class DesignSelection(Strict):
    job_id: str = Field(min_length=1, max_length=64)
    preview: str = Field(pattern=r"^[0-9a-f]{64}$")


class SchemeSwitch(Strict):
    scheme: Literal["unique", "grouped"]
    assisted: bool = False
    recreate: bool = False
    expected_head: str | None = None
    expected_target: str | None = None
    expected_job: str | None = None


class Revision(Strict):
    parent_id: str | None = None
    batch_id: str
    stage: Literal[1, 2, 3]
    scheme: Literal["unique", "grouped"] | None = None
    title: str = Field(min_length=1, max_length=160)
    scope: Literal["finite", "open"] = "finite"
    write_combination_limits: bool = False
    groups: list[Group] = Field(min_length=1, max_length=1000)
    claims: list[Claim] = Field(default_factory=lambda: [Claim(id="C1")], min_length=1, max_length=40)
    case_evidence_ids: list[str] = Field(default_factory=list, max_length=100)
    support_evidence_ids: list[str] = Field(default_factory=list, max_length=100)
    prior_document_ids: list[str] = Field(default_factory=list, max_length=100)
    reason: str = Field("", max_length=2000)

    @model_validator(mode="after")
    def validate_claims(self):
        names = {g.name for g in self.groups}
        if len(names) != len(self.groups):
            raise ValueError("系列名称必须唯一。")
        seen = set()
        independent_groups = set()
        parent_scopes = {}
        for claim in self.claims:
            if claim.id in seen or (claim.parent and claim.parent not in seen):
                raise ValueError("条款编号必须唯一，从属项须引用其前面的条款。")
            if claim.groups is not None and (not claim.groups or not set(claim.groups) <= names):
                raise ValueError("条款范围必须引用已存在的系列。")
            inherited = parent_scopes[claim.parent] if claim.parent else names
            scope = set(claim.groups) if claim.groups is not None else inherited
            if not scope <= inherited:
                raise ValueError("从属项只能选择母项所含通式。")
            parent_scopes[claim.id] = scope
            if not set(claim.combinations) <= scope or (not claim.parent and claim.combinations):
                raise ValueError("从属组合必须限定在条款引用的通式内。")
            for combos in claim.combinations.values():
                if len(combos) > 50000 or any(len(combo) > 100 or any(not part or len(part)>4000 for part in combo) for combo in combos):
                    raise ValueError("从属组合或片段超出支持范围。")
            if not claim.parent:
                independent_groups.update(scope)
            seen.add(claim.id)
        if independent_groups != names:
            raise ValueError("每套通式均须纳入至少一个独立项。")
        if self.claims[0].parent is not None:
            raise ValueError("首项应为独立项。")
        if self.scope == "finite" and any(claim.text for claim in self.claims):
            raise ValueError("加入自由文字限定时，请标为部分核算。")
        return self


class AiReadIn(Strict):
    allow_external: bool = Field(False, strict=True)
    pages: list[Annotated[int, Field(ge=1, le=1200)]] | None = Field(None, max_length=20)


class EvidenceIn(Strict):
    page: int = Field(ge=1, le=10000)
    section: Literal["claim", "example", "description", "figure"]
    label: str = Field(min_length=1, max_length=120)
    excerpt: str = Field(min_length=1, max_length=12000)
    smiles: str | None = Field(None, max_length=4000)


class PacketIn(Strict):
    task: Literal["scaffold", "layering", "prior_art"]
    revision_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    question: str = Field("", max_length=1600)
    model: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")


class CasePreviewIn(Strict):
    revision_id: str
    guidance: str = Field("", max_length=1600)


class UpperLayeringIn(Strict):
    revision_id: str
    model: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")


class UpperLayeringChoice(Strict):
    candidate_id: str = Field(pattern=r"^U[1-9]\d?$")
    case_ids: list[str] = Field(min_length=1, max_length=4)
    support_ids: list[str] = Field(default_factory=list, max_length=2)
    reason: str = Field(min_length=1, max_length=500)
    category_max: int = Field(default=0, ge=0, le=6)


class CombinationEdit(Strict):
    group: str = Field(min_length=1, max_length=100)
    add: list[list[str]] = Field(default_factory=list, max_length=100)
    remove: list[list[str]] = Field(default_factory=list, max_length=100)


class DependentLayer(Strict):
    parent_layer: int = Field(ge=0, le=39)
    combinations: dict[str, list[list[str]]] = Field(default_factory=dict, max_length=30)
    restrict: dict[str, list[str]] = Field(default_factory=dict, max_length=30)
    text: str = Field(min_length=1, max_length=500)
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def one_style(self):
        if bool(self.combinations) == bool(self.restrict):
            raise ValueError("每条从属层请按整组组合或按位点限定其中一种。")
        for values in self.restrict.values():
            if not values or len(values) > 500 or any(not value or len(value) > 4000 for value in values):
                raise ValueError("位点限定的取值超出支持范围。")
        return self


class LayeringPlan(Strict):
    edits: list[CombinationEdit] = Field(default_factory=list, max_length=30)
    observed_dependent: bool = False
    dependent_combinations: dict[str, list[list[str]]] = Field(default_factory=dict, max_length=30)
    layers: list[DependentLayer] = Field(default_factory=list, max_length=10)
    review_gap: str = Field("", max_length=1200)

    @model_validator(mode="after")
    def validate_layers(self):
        if self.layers and (self.observed_dependent or self.dependent_combinations):
            raise ValueError("逐层建议请使用统一的从属层级。")
        for index, layer in enumerate(self.layers):
            if layer.parent_layer > index:
                raise ValueError("从属层须引用独立项或前面的一层。")
        return self


class FallbackExplanation(Strict):
    model: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    notes: list[Annotated[str, Field(max_length=1200)]] = Field(default_factory=list, max_length=3)


class Suggestion(Strict):
    severity: Literal["info", "warning", "major"]
    text: str = Field(min_length=1, max_length=2200)
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    claim_id: str | None = None
    compound_id: str | None = None
    site: str | None = Field(None, max_length=60)
    candidate_id: str | None = None
    alternative_core: str | None = Field(None, max_length=4000)
    model: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    layering: LayeringPlan | None = None
    fallback: FallbackExplanation | None = None


class Feedback(Strict):
    packet_id: str
    source: Literal["workbuddy", "human", "approved_api", "ollama_lab", "deepseek", "workbuddy_api", "workbuddy_sdk", "program"]
    suggestions: list[Suggestion] = Field(min_length=1, max_length=20)


class Resolve(Strict):
    status: Literal["accepted", "dismissed", "open"]
    reason: str = Field(min_length=1, max_length=1800)
    applied_revision_id: str | None = None


class ApplyLayering(Strict):
    reason: str = Field(min_length=1, max_length=1600)


class PriorPreview(Strict):
    base_revision_id: str
    document_ids: list[str] = Field(min_length=1, max_length=100)
    excluded_structures: list[str] = Field(default_factory=list, max_length=1000)
    dependent_structures: dict[str, list[str]] = Field(default_factory=dict, max_length=40)

    @model_validator(mode="after")
    def size(self):
        values = self.excluded_structures + [key for group in self.dependent_structures.values() for key in group]
        if any(len(group) > 1000 for group in self.dependent_structures.values()) or any(not key or len(key) > 4000 for key in values):
            raise ValueError("所选结构超出允许范围。")
        return self


class SavePrior(Strict):
    plan: PriorPreview
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1600)


class PublishGuidance(Strict):
    evidence_id: str
    text: str = Field(min_length=1, max_length=900)


class Review(Strict):
    manuscript_serial: int | None = Field(None, ge=0, strict=True)
    stereo_generation: int | None = Field(None, ge=0, strict=True)
    expected_result_digest: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    note: str = Field("", max_length=1800)
    acknowledge_differences: bool = False


class FeedbackNote(Strict):
    text: str = Field(min_length=1, max_length=2000)
    page: str = Field("", max_length=200)

