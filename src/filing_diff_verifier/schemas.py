"""Frozen shared schemas for Route C v0.1: 10-K Segment Disclosure Inter-Period Verifier.

Shared contract between Codex (parser, numeric checks, evidence checks, eval runner)
and Antigravity (EDGAR ingestion, AI extractor, baseline, pipeline, CLI, Starlette review UI).

Design invariants:
1. SystemVerdict (3-state evidence verdict) is strictly separated from HumanReviewStatus.
2. Runtime / parse / model errors use TaskStatus.FAILED and never masquerade as INSUFFICIENT_EVIDENCE.
3. Monetary amounts use Decimal in Python and serialize as decimal strings.
4. Every EvidenceRef binds to filing_id + anchor_id + exact_quote for deterministic grounding.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field, field_serializer


class SystemVerdict(str, Enum):
    """3-state system verdict for each pre-registered check_id."""

    EVIDENCE_SUPPORTS_CHANGE = "evidence_supports_change"
    EVIDENCE_SUPPORTS_NO_CHANGE = "evidence_supports_no_change"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class HumanReviewStatus(str, Enum):
    """PO / analyst review decision stored independently from SystemVerdict."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    FALSE_POSITIVE = "false_positive"
    NEEDS_FOLLOWUP = "needs_followup"


class TaskStatus(str, Enum):
    """Execution status of a verification run."""

    COMPLETED = "completed"
    FAILED = "failed"


class ChangeType(str, Enum):
    """Supported segment disclosure change categories in v0.1."""

    SEGMENT_RENAME = "segment_rename"
    SEGMENT_MERGE_OR_SPLIT = "segment_merge_or_split"
    SEGMENT_RECLASSIFICATION_RESTATED = "segment_reclassification_restated"
    PRESENTATION_CHANGE = "presentation_change"
    COMPARATIVE_VALUE_MISMATCH = "comparative_value_mismatch"
    NO_CHANGE = "no_change"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class NumericComparability(str, Enum):
    """Deterministic numeric comparability status."""

    COMPARABLE = "comparable"
    INCOMPARABLE = "incomparable"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class FactScope(str, Enum):
    """Explicit reporting scope of a segment-note monetary fact (v0.2)."""

    REPORTABLE_SEGMENT = "reportable_segment"
    SEGMENT_COMPONENT = "segment_component"
    REPORTABLE_SEGMENTS_TOTAL = "reportable_segments_total"
    CONSOLIDATED = "consolidated"
    UNALLOCATED = "unallocated"
    UNKNOWN = "unknown"


class FilingSnapshot(BaseModel):
    """Immutable metadata for a downloaded SEC 10-K filing snapshot (EDGAR manifest)."""

    snapshot_id: str
    ticker: str
    company_name: str
    cik: str
    accession_number: str
    form_type: str = "10-K"
    fiscal_year: int
    fiscal_year_end: str
    filing_date: str
    source_url: str
    local_html_path: str
    content_sha256: str


class NoteLocator(BaseModel):
    """Explicit target Segment Note locator registered per filing snapshot."""

    heading_pattern: str = Field(
        ..., description="Regex or heading phrase identifying the target Segment Note"
    )
    end_heading_pattern: Optional[str] = Field(
        default=None,
        description="Optional regex marking the next Note heading to bound extraction",
    )
    expected_segments: list[str] = Field(default_factory=list)
    table_keywords: list[str] = Field(
        default_factory=lambda: ["Net revenue", "Revenue", "Operating income"]
    )


class SnapshotSpec(BaseModel):
    """Input spec passed to segment_parser.parse_snapshot(snapshot)."""

    filing_id: str = Field(..., description="Unique filing ID, e.g. AMD_FY2024_10K")
    ticker: str
    company_name: str
    cik: str
    accession_number: str
    fiscal_year: int
    fiscal_year_end: str
    filing_date: str
    source_url: str
    html_path: str
    content_sha256: str
    note_locator: NoteLocator


class TextAnchor(BaseModel):
    """Stable, repeatable evidence anchor inside a parsed Segment Note."""

    anchor_id: str = Field(..., description="Deterministic ID, e.g. p_001 or t_001")
    filing_id: str
    kind: str = Field(..., description="'paragraph' or 'table'")
    section_title: str
    text: str
    row_headers: list[str] = Field(default_factory=list)
    col_headers: list[str] = Field(default_factory=list)
    unit_hint: Optional[str] = None


class NumericFact(BaseModel):
    """Deterministic numeric fact extracted from a Segment Note table and/or Inline XBRL."""

    fact_id: str
    filing_id: str
    anchor_id: str
    segment: str
    metric: str = Field(default="revenue", description="e.g. revenue, operating_income")
    scope: FactScope = Field(
        default=FactScope.UNKNOWN,
        description="Explicit reporting scope (reportable_segment, consolidated, etc.)",
    )
    period_label: str = Field(..., description="Normalized fiscal year, e.g. FY2024")
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    value: Decimal
    unit: str = Field(default="USD_MILLIONS")
    scale: int = Field(default=6)
    sign: int = Field(default=1)
    raw_text: str
    row_label: str
    col_header: str
    ixbrl_concept: Optional[str] = None
    ixbrl_context_ref: Optional[str] = None
    ixbrl_dimension_member: Optional[str] = None
    ixbrl_verified: bool = False
    ixbrl_note: str = ""

    @field_serializer("value")
    def _serialize_decimal(self, v: Decimal) -> str:
        return format(v, "f")


class ParsedFiling(BaseModel):
    """Output of segment_parser.parse_snapshot(snapshot)."""

    snapshot: SnapshotSpec
    note_found: bool = True
    note_heading: str = ""
    anchors: list[TextAnchor] = Field(default_factory=list)
    facts: list[NumericFact] = Field(default_factory=list)
    parse_warnings: list[str] = Field(default_factory=list)
    coverage: dict[str, int] = Field(default_factory=dict)


class CheckSpec(BaseModel):
    """A pre-registered segment disclosure check item within a PairSpec."""

    check_id: str
    title: str
    segment_old: Optional[str] = None
    segment_new: Optional[str] = None
    old_scope: Optional[FactScope] = None
    new_scope: Optional[FactScope] = None
    metric: str = "revenue"
    historical_period: Optional[str] = Field(
        default=None, description="Shared historical fiscal year to cross-check, e.g. FY2024"
    )
    requires_dual_period_evidence: bool = True
    notes: str = ""


class PairSpec(BaseModel):
    """Input specification for a dual-period 10-K comparison run."""

    pair_id: str
    ticker: str
    split: str = Field(default="dev", description="'dev' or 'holdout'")
    old_filing: SnapshotSpec
    new_filing: SnapshotSpec
    checks: list[CheckSpec] = Field(default_factory=list)


class NumericCheck(BaseModel):
    """Output of numeric_checks.check_numeric for one CheckSpec."""

    check_id: str
    segment_old: Optional[str] = None
    segment_new: Optional[str] = None
    old_scope: Optional[FactScope] = None
    new_scope: Optional[FactScope] = None
    metric: str = "revenue"
    historical_period: Optional[str] = None
    comparability: NumericComparability
    old_fact_id: Optional[str] = None
    new_fact_id: Optional[str] = None
    old_value: Optional[Decimal] = None
    new_value: Optional[Decimal] = None
    old_unit: Optional[str] = None
    new_unit: Optional[str] = None
    old_period: Optional[str] = None
    new_period: Optional[str] = None
    delta: Optional[Decimal] = None
    yoy_pct: Optional[Decimal] = None
    old_anchor_id: Optional[str] = None
    new_anchor_id: Optional[str] = None
    reason: str = ""
    is_reclassification_risk: bool = False

    @field_serializer("old_value", "new_value", "delta", "yoy_pct")
    def _serialize_opt_decimal(self, v: Optional[Decimal]) -> Optional[str]:
        return format(v, "f") if v is not None else None


class EvidenceRef(BaseModel):
    """Exact quote citation bound to a filing and anchor."""

    filing_id: str
    anchor_id: str
    exact_quote: str
    row_label: Optional[str] = None
    col_header: Optional[str] = None
    period_label: Optional[str] = None
    unit: Optional[str] = None


class CandidateChange(BaseModel):
    """Single candidate produced by extractor.extract_candidates."""

    check_id: str
    proposed_verdict: SystemVerdict
    change_type: ChangeType
    summary: str
    rationale: str
    referenced_fact_ids: list[str] = Field(default_factory=list)
    old_evidence: list[EvidenceRef] = Field(default_factory=list)
    new_evidence: list[EvidenceRef] = Field(default_factory=list)
    claims_growth_despite_reclass: bool = False


class CandidateBatch(BaseModel):
    """Output of extractor.extract_candidates."""

    pair_id: str
    extractor_name: str = Field(..., description="'llm', 'baseline', or 'fixed_fixture'")
    model_name: Optional[str] = None
    candidates: list[CandidateChange] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class EvidenceValidation(BaseModel):
    """Deterministic grounding check result for a single EvidenceRef."""

    ref: EvidenceRef
    quote_found: bool
    filing_matched: bool
    anchor_found: bool
    error: Optional[str] = None


class CheckResult(BaseModel):
    """Final verified result for one pre-registered check_id (output of evidence_checks.verify_checks)."""

    check_id: str
    title: str
    metric: str = Field(default="revenue", description="Checked metric for UI filtering (v0.2)")
    system_verdict: SystemVerdict
    change_type: ChangeType
    summary: str
    rationale: str
    numeric_check: Optional[NumericCheck] = None
    old_evidence_validations: list[EvidenceValidation] = Field(default_factory=list)
    new_evidence_validations: list[EvidenceValidation] = Field(default_factory=list)
    quote_grounding_passed: bool = False
    raw_quote_grounding_passed: bool = False
    evidence_supports_conclusion: bool = False
    downgraded_from: Optional[SystemVerdict] = None
    failure_reasons: list[str] = Field(default_factory=list)


class VerificationReport(BaseModel):
    """Serializable report produced by pipeline.run_pair."""

    report_id: str
    pair_id: str
    ticker: str
    split: str
    extractor_name: str
    model_name: Optional[str] = None
    status: TaskStatus = TaskStatus.COMPLETED
    error_message: Optional[str] = None
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    old_filing: SnapshotSpec
    new_filing: SnapshotSpec
    old_anchors: list[TextAnchor] = Field(default_factory=list)
    new_anchors: list[TextAnchor] = Field(default_factory=list)
    old_facts: list[NumericFact] = Field(default_factory=list)
    new_facts: list[NumericFact] = Field(default_factory=list)
    numeric_checks: list[NumericCheck] = Field(default_factory=list)
    results: list[CheckResult] = Field(default_factory=list)


class HumanReviewRecord(BaseModel):
    """PO review state stored in SQLite, linked by report_id + check_id."""

    report_id: str
    check_id: str
    status: HumanReviewStatus = HumanReviewStatus.PENDING
    note: str = ""
    reviewer: str = "PO"
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
