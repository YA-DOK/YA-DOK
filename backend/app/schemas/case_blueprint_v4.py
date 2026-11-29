"""YA-DOK v4.0 draft contract. Structural validation is not clinical approval."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ID = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*$')]
Text = Annotated[str, Field(min_length=1)]
Scalar = str | int | float | bool
Origin = Literal['record', 'clinician_authored', 'ai_proposed']
ObservationStatus = Literal['documented', 'not_documented', 'uncertain']
TestStatus = Literal['performed', 'not_performed', 'not_documented', 'uncertain']
ResultStatus = Literal['available', 'not_available', 'not_documented', 'uncertain']
Relevance = Literal['essential', 'helpful', 'optional', 'not_indicated']

class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, str_strip_whitespace=True)

class SourceRef(StrictModel):
    id: ID
    kind: Literal['excel', 'document', 'synthetic_fixture']
    import_id: Text
    name: Text
    row: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def excel_locator(self):
        if self.kind in ('excel', 'synthetic_fixture') and self.row is None:
            raise ValueError('tabular source needs a row number')
        return self

class Evidence(StrictModel):
    origin: Origin
    source_ref_id: ID | None = None
    column: Text | None = None
    page: Text | None = None
    excerpt: Text | None = None
    authored_by: Text | None = None
    fact_ids: list[ID] = Field(default_factory=list)
    medical_reference_ids: list[ID] = Field(default_factory=list)

    @model_validator(mode='after')
    def origin_requirements(self):
        if self.origin == 'record':
            if not self.source_ref_id or not (self.column or self.page):
                raise ValueError('record evidence requires source and column/page')
        elif self.origin == 'clinician_authored' and not self.authored_by:
            raise ValueError('clinician-authored evidence requires authored_by')
        elif self.origin == 'ai_proposed' and not self.authored_by:
            raise ValueError('AI proposal requires generator identifier in authored_by')
        return self


def require_evidence(evidence: list[Evidence], *, record_only=False, clinical=False):
    if not evidence:
        raise ValueError('documented content requires evidence')
    if record_only and any(e.origin != 'record' for e in evidence):
        raise ValueError('record-only content cannot use authored or AI evidence')
    if clinical and any(e.origin == 'ai_proposed' for e in evidence):
        raise ValueError('AI-proposed information cannot be a clinical fact')

class Meta(StrictModel):
    title: Text | None = None
    subtitle: Text | None = None
    short_brief: Text | None = None
    specialty: Text | None = None
    setting: Text | None = None
    content_language: Text = 'en'
    difficulty: Literal['easy','moderate','difficult'] | None = None
    estimated_duration_minutes: int | None = Field(default=None, ge=1)
    thumbnail: Text | None = None
    source_refs: list[SourceRef] = Field(default_factory=list)
    field_evidence: dict[Literal['title','subtitle','short_brief','specialty','setting','difficulty','estimated_duration_minutes','thumbnail'], list[Evidence]] = Field(default_factory=dict)
    anonymized: bool = False
    review_status: Literal['draft','reviewed','approved'] = 'draft'
    reviewed_by: Text | None = None

    @model_validator(mode='after')
    def metadata_evidence(self):
        for k in ('specialty', 'setting'):
            if getattr(self,k) is not None:
                require_evidence(self.field_evidence.get(k, []), clinical=True)
        for k, evidence in self.field_evidence.items():
            if getattr(self,k) is None:
                raise ValueError(f'meta.{k} has evidence but no value')
            require_evidence(evidence)
        return self

class Age(StrictModel):
    value: float = Field(ge=0)
    unit: Literal['hours','days','weeks','months','years']
    precision: Literal['as_recorded','exact','approximate','unknown'] = 'as_recorded'
    evidence: list[Evidence]

    @model_validator(mode='after')
    def evidence_required(self):
        require_evidence(self.evidence, clinical=True)
        return self

class Patient(StrictModel):
    display_name: Text | None = None
    age: Age | None = None
    sex: Literal['male','female','other'] | None = None
    weight_kg: float | None = Field(default=None, gt=0)
    height_cm: float | None = Field(default=None, gt=0)
    weight_fact_id: ID | None = None
    height_fact_id: ID | None = None
    field_evidence: dict[Literal['display_name','sex'],list[Evidence]] = Field(default_factory=dict)

    @model_validator(mode='after')
    def patient_evidence(self):
        if self.sex is not None:
            require_evidence(self.field_evidence.get('sex', []), clinical=True)
        for k, ev in self.field_evidence.items():
            if getattr(self,k) is None:
                raise ValueError(f'patient.{k} has evidence but no value')
            require_evidence(ev)
        for val, ref in ((self.weight_kg,self.weight_fact_id),(self.height_cm,self.height_fact_id)):
            if (val is None) != (ref is None):
                raise ValueError('display measurements require canonical exam fact ID and value')
        return self

class Persona(StrictModel):
    respondent_role: Text | None = None
    speech_language: Text = 'ar-EG'
    speech_style: Text | None = None
    emotional_state: Text | None = None
    verbosity: Literal['short','medium','long'] = 'short'
    opening_line: Text | None = None
    evidence: list[Evidence] = Field(default_factory=list)

class HistoryFact(StrictModel):
    id: ID
    category: Text
    text: Text | None = None
    status: Literal['present','absent','not_documented','uncertain']
    timing: Text | None = None
    evidence: list[Evidence] = Field(default_factory=list)

    @model_validator(mode='after')
    def status_consistency(self):
        if self.status == 'not_documented':
            if self.text is not None or self.timing is not None:
                raise ValueError('undocumented history cannot assert a fact or timing')
        else:
            if self.text is None:
                raise ValueError('documented/uncertain history requires text')
            require_evidence(self.evidence, clinical=True)
        if any(e.origin == 'ai_proposed' for e in self.evidence):
            raise ValueError('AI proposals cannot be history facts')
        return self

class ExamFact(StrictModel):
    id: ID
    system: Text
    label: Text
    type: Text
    value: Scalar | None = None
    unit: Text | None = None
    finding: Text | None = None
    status: ObservationStatus
    abnormal: bool | None = None
    evidence: list[Evidence] = Field(default_factory=list)

    @model_validator(mode='after')
    def status_consistency(self):
        if self.status == 'not_documented':
            if any(x is not None for x in (self.value,self.unit,self.finding,self.abnormal)):
                raise ValueError('undocumented examination cannot assert findings or normality')
        else:
            if self.value is None and self.finding is None:
                raise ValueError('documented/uncertain examination requires a finding or value')
            require_evidence(self.evidence, clinical=True)
        if self.status == 'uncertain' and self.abnormal is not None:
            raise ValueError('uncertain exam cannot assert normality')
        if self.unit is not None and self.value is None:
            raise ValueError('unit without value')
        if any(e.origin == 'ai_proposed' for e in self.evidence):
            raise ValueError('AI proposals cannot be exam facts')
        return self

class InvestigationResult(StrictModel):
    id: ID
    label: Text
    status: ResultStatus
    value: Scalar | None = None
    unit: Text | None = None
    ref_range: Text | None = None
    flag: Literal['low','normal','high','positive','negative','abnormal'] | None = None
    evidence: list[Evidence] = Field(default_factory=list)

    @model_validator(mode='after')
    def result_consistency(self):
        if self.status == 'available' and self.value is None:
            raise ValueError('available result requires value')
        if self.status in ('not_available','not_documented') and any(x is not None for x in (self.value,self.unit,self.flag,self.ref_range)):
            raise ValueError('unavailable result cannot assert values, units, ranges or flags')
        if self.status == 'uncertain' and self.flag is not None:
            raise ValueError('uncertain result cannot assert a flag')
        if self.value is not None or self.status in ('available','not_available','uncertain'):
            require_evidence(self.evidence, clinical=True)
        if any(e.origin == 'ai_proposed' for e in self.evidence):
            raise ValueError('AI proposals cannot be investigation results')
        return self

class InvestigationItem(StrictModel):
    id: ID
    label: Text
    status: TestStatus
    result_status: Literal['available','partial','not_available','not_documented','uncertain'] = 'not_documented'
    modality: Text | None = None
    body_part: Text | None = None
    report_text: Text | None = None
    asset_ref: Text | None = None
    results: list[InvestigationResult] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)

    @model_validator(mode='after')
    def test_consistency(self):
        if self.status != 'not_documented':
            require_evidence(self.evidence, clinical=True)
        if any(e.origin == 'ai_proposed' for e in self.evidence):
            raise ValueError('AI proposals cannot be performed tests')
        has_result = bool(self.report_text or self.asset_ref or any(r.value is not None for r in self.results))
        if self.status in ('not_performed','not_documented') and (has_result or self.results or self.result_status != 'not_documented'):
            raise ValueError('unperformed/undocumented test cannot have results')
        if self.result_status in ('available','partial') and not has_result:
            raise ValueError('available/partial test requires a result, report or asset')
        if self.result_status in ('not_available','not_documented') and has_result:
            raise ValueError('unavailable test cannot contain available findings')
        if self.status == 'uncertain' and self.result_status == 'available':
            raise ValueError('uncertain test cannot assert a fully available result')
        return self

class InvestigationGroup(StrictModel):
    status: TestStatus = 'not_documented'
    items: list[InvestigationItem] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)

    @model_validator(mode='after')
    def group_consistency(self):
        if self.status != 'not_documented':
            require_evidence(self.evidence, clinical=True)
        if any(e.origin == 'ai_proposed' for e in self.evidence):
            raise ValueError('AI proposals cannot be investigation group facts')
        if self.status in ('not_performed','not_documented') and self.items:
            raise ValueError('unperformed/undocumented group must be empty')
        if self.status == 'performed' and not any(i.status == 'performed' for i in self.items):
            raise ValueError('performed group must contain a performed test')
        if self.status == 'uncertain' and any(i.status == 'performed' for i in self.items):
            raise ValueError('group with a performed test must be performed')
        return self

class Investigations(StrictModel):
    laboratory: InvestigationGroup = Field(default_factory=InvestigationGroup)
    imaging: InvestigationGroup = Field(default_factory=InvestigationGroup)
    other: InvestigationGroup = Field(default_factory=InvestigationGroup)

class RecordStatement(StrictModel):
    id: ID
    text: Text
    evidence: list[Evidence]

    @model_validator(mode='after')
    def original_record(self):
        require_evidence(self.evidence, record_only=True)
        return self

class FinalDiagnosis(StrictModel):
    id: ID
    label: Text
    certainty: Literal['confirmed','provisional','uncertain','not_documented'] = 'not_documented'
    evidence: list[Evidence]

    @model_validator(mode='after')
    def original_record(self):
        require_evidence(self.evidence, record_only=True)
        return self

class GroundTruth(StrictModel):
    final_diagnosis: FinalDiagnosis | None = None
    recorded_differentials: list[RecordStatement] = Field(default_factory=list)
    actual_management: list[RecordStatement] = Field(default_factory=list)
    recommended_management_in_record: list[RecordStatement] = Field(default_factory=list)
    outcome_in_record: RecordStatement | None = None
    secondary_findings: list[RecordStatement] = Field(default_factory=list)
    severity: RecordStatement | None = None

class MedicalReference(StrictModel):
    id: ID
    title: Text
    organization: Text | None = None
    url: Text | None = None
    version_or_date: Text | None = None

class EducationalStatement(StrictModel):
    id: ID
    text: Text
    evidence: list[Evidence]

    @model_validator(mode='after')
    def evidence_required(self):
        require_evidence(self.evidence)
        return self

class DifferentialCandidate(StrictModel):
    id: ID
    label: Text
    rationale: Text | None = None
    evidence: list[Evidence]

    @model_validator(mode='after')
    def evidence_required(self):
        require_evidence(self.evidence)
        return self

class RelevanceRating(StrictModel):
    item_id: ID
    relevance: Relevance
    evidence: list[Evidence]

    @model_validator(mode='after')
    def evidence_required(self):
        require_evidence(self.evidence)
        return self

class DifficultyFactors(StrictModel):
    presentation_typicality: Literal['typical','atypical'] | None = None
    distractor_similarity: Literal['low','medium','high'] | None = None
    evidence: list[Evidence] = Field(default_factory=list)

class EducationalContent(StrictModel):
    diagnosis_leak_terms: list[Text] = Field(default_factory=list)
    differential_candidates: list[DifferentialCandidate] = Field(default_factory=list)
    expected_management: list[EducationalStatement] = Field(default_factory=list)
    learning_objectives: list[EducationalStatement] = Field(default_factory=list)
    debrief: EducationalStatement | None = None
    relevance_by_item_id: list[RelevanceRating] = Field(default_factory=list)
    difficulty_factors: DifficultyFactors | None = None
    hint_content: list[EducationalStatement] = Field(default_factory=list)
    medical_references: list[MedicalReference] = Field(default_factory=list)

class CaseBlueprintV40(StrictModel):
    schema_version: Literal['4.0']
    case_id: Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{3,}$')] | None
    meta: Meta
    patient: Patient
    persona: Persona
    clinical_history: list[HistoryFact]
    physical_examination: list[ExamFact]
    investigations: Investigations
    ground_truth: GroundTruth
    educational_content: EducationalContent

    @model_validator(mode='after')
    def cross_references(self):
        def unique(items, key='id'):
            ids = [getattr(i,key) for i in items]
            if len(ids) != len(set(ids)):
                raise ValueError(f'duplicate {key}')
            return set(ids)
        source_ids = unique(self.meta.source_refs)
        sources = {s.id:s for s in self.meta.source_refs}
        medical_ids = unique(self.educational_content.medical_references)
        groups = [self.investigations.laboratory,self.investigations.imaging,self.investigations.other]
        tests = [i for g in groups for i in g.items]
        results = [r for i in tests for r in i.results]
        truth = self.ground_truth
        record_items = [*truth.recorded_differentials,*truth.actual_management,*truth.recommended_management_in_record,*truth.secondary_findings,*[i for i in (truth.final_diagnosis,truth.outcome_in_record,truth.severity) if i is not None]]
        facts = [*self.clinical_history,*self.physical_examination,*tests,*results,*record_items]
        fact_ids = unique(facts)
        ed = self.educational_content
        proposals = [*ed.differential_candidates,*ed.expected_management,*ed.learning_objectives,*ed.hint_content,*([ed.debrief] if ed.debrief else [])]
        unique([*facts,*proposals])
        unique(ed.relevance_by_item_id,'item_id')
        relevance_ids = {i.id for i in [*self.clinical_history,*self.physical_examination,*tests]}
        for rating in ed.relevance_by_item_id:
            if rating.item_id not in relevance_ids:
                raise ValueError('relevance references missing or unsupported item')
            if rating.relevance == 'not_indicated' and rating.item_id not in {i.id for i in tests}:
                raise ValueError('not_indicated reserved for investigations')
        for key, ref, unit in [('weight_kg',self.patient.weight_fact_id,'kg'),('height_cm',self.patient.height_fact_id,'cm')]:
            if ref is not None:
                fact = next((i for i in self.physical_examination if i.id == ref),None)
                if fact is None or fact.status != 'documented' or fact.unit != unit or isinstance(fact.value,bool) or not isinstance(fact.value,(float,int)) or fact.value != getattr(self.patient,key):
                    raise ValueError(f'{key} conflicts with canonical exam fact')
        def check_evidence(node):
            if isinstance(node,Evidence):
                if node.source_ref_id is not None:
                    if node.source_ref_id not in source_ids:
                        raise ValueError('unknown source reference')
                    source = sources[node.source_ref_id]
                    if node.origin == 'record' and ((source.kind == 'document' and not node.page) or (source.kind != 'document' and not node.column)):
                        raise ValueError('source locator does not match source type')
                if not set(node.fact_ids) <= fact_ids:
                    raise ValueError('unknown fact reference')
                if not set(node.medical_reference_ids) <= medical_ids:
                    raise ValueError('unknown medical reference')
            elif isinstance(node,BaseModel):
                for k in type(node).model_fields:
                    check_evidence(getattr(node,k))
            elif isinstance(node,list):
                for i in node:
                    check_evidence(i)
            elif isinstance(node,dict):
                for i in node.values():
                    check_evidence(i)
        check_evidence(self)
        return self


def publication_preflight(case: CaseBlueprintV40) -> list[str]:
    """Necessary local checks only. Never grants permission or clinical approval."""
    issues = []
    if not case.case_id:
        issues.append('case_id missing')
    for k in ('title','short_brief','specialty','setting'):
        if not getattr(case.meta,k):
            issues.append(f'meta.{k} missing')
    if not case.meta.source_refs:
        issues.append('source references missing')
    if any(s.kind == 'synthetic_fixture' for s in case.meta.source_refs):
        issues.append('synthetic example: not eligible for real clinical publication')
    if not case.meta.anonymized:
        issues.append('privacy review not attested')
    if case.meta.review_status != 'approved' or not case.meta.reviewed_by:
        issues.append('clinical approval metadata missing; authoritative approval must be checked separately')
    if case.patient.age is None:
        issues.append('patient age missing')
    if not case.persona.respondent_role or not case.persona.opening_line:
        issues.append('persona incomplete')
    if not any(x.status in ('present','absent') for x in case.clinical_history):
        issues.append('known clinical history missing')
    if case.ground_truth.final_diagnosis is None or case.ground_truth.final_diagnosis.certainty != 'confirmed':
        issues.append('confirmed final diagnosis missing')
    if not case.educational_content.expected_management:
        issues.append('educational management missing')
    for item in case.educational_content.expected_management:
        if not any(e.medical_reference_ids for e in item.evidence):
            issues.append(f'{item.id}: educational management requires reference')
    return issues
