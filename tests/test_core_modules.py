"""Core unit and synthetic regression tests for parser, numeric checks, evidence checks, and eval runner."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from filing_diff.eval_runner import evaluate_report
from filing_diff.evidence_checks import verify_checks
from filing_diff.numeric_checks import check_numeric
from filing_diff.schemas import (
    CandidateBatch,
    CandidateChange,
    ChangeType,
    CheckSpec,
    EvidenceRef,
    FactScope,
    NoteLocator,
    NumericComparability,
    NumericFact,
    PairSpec,
    ParsedFiling,
    SnapshotSpec,
    SystemVerdict,
    TaskStatus,
    TextAnchor,
    VerificationReport,
)
from filing_diff.segment_parser import parse_snapshot

ROOT = Path(__file__).resolve().parents[1]


def _make_snapshot(filing_id: str, fy: int, cik: str = "0000002488") -> SnapshotSpec:
    return SnapshotSpec(
        filing_id=filing_id,
        ticker="TEST",
        company_name="TEST CORP",
        cik=cik,
        accession_number=f"0000002488-{fy}-000001",
        fiscal_year=fy,
        fiscal_year_end=f"{fy}-12-31",
        filing_date=f"{fy + 1}-02-01",
        source_url=f"https://example.com/{filing_id}.htm",
        html_path=f"dummy/{filing_id}.htm",
        content_sha256="0" * 64,
        note_locator=NoteLocator(heading_pattern="Note 4"),
    )


def _make_fact(
    filing_id: str,
    anchor_id: str,
    segment: str,
    value: str,
    period: str = "FY2024",
    unit: str = "USD_MILLIONS",
    scale: int = 6,
    dim: str = "us-gaap:StatementBusinessSegmentsAxis=test:AlphaMember",
    verified: bool = True,
    period_start: str = "2024-01-01",
    period_end: str = "2024-12-31",
) -> NumericFact:
    return NumericFact(
        fact_id=f"{filing_id}:{anchor_id}",
        filing_id=filing_id,
        anchor_id=anchor_id,
        segment=segment,
        metric="revenue",
        scope=FactScope.REPORTABLE_SEGMENT,
        period_label=period,
        period_start=period_start,
        period_end=period_end,
        value=Decimal(value),
        unit=unit,
        scale=scale,
        sign=1,
        raw_text=value,
        row_label=segment,
        col_header=period_end,
        ixbrl_concept="us-gaap:Revenues",
        ixbrl_context_ref="c1",
        ixbrl_dimension_member=dim,
        ixbrl_verified=verified,
    )


def test_real_amd_parser_determinism_and_ixbrl():
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    old1 = parse_snapshot(pair.old_filing, base_dir=ROOT)
    old2 = parse_snapshot(pair.old_filing, base_dir=ROOT)
    assert [a.anchor_id for a in old1.anchors] == [a.anchor_id for a in old2.anchors]
    assert old1.coverage["revenue_facts"] == 15
    assert old1.coverage["ixbrl_verified"] == 15

    new1 = parse_snapshot(pair.new_filing, base_dir=ROOT)
    assert new1.coverage["revenue_facts"] == 18
    assert new1.coverage["ixbrl_verified"] == 18


def test_numeric_checks_unit_period_reclass_and_missing():
    old_snap = _make_snapshot("OLD_10K", 2024)
    new_snap = _make_snapshot("NEW_10K", 2025)

    old = ParsedFiling(
        snapshot=old_snap,
        facts=[
            _make_fact("OLD_10K", "t1", "Alpha", "1000", unit="USD_MILLIONS", scale=6),
            _make_fact("OLD_10K", "t2", "Beta", "500", period="FY2024", period_end="2024-12-31"),
            _make_fact("OLD_10K", "t3", "Gamma", "700"),
        ],
    )
    new = ParsedFiling(
        snapshot=new_snap,
        facts=[
            _make_fact("NEW_10K", "t1", "Alpha", "1000000", unit="USD_THOUSANDS", scale=3),
            _make_fact("NEW_10K", "t2", "Beta", "500", period="FY2024", period_end="2024-12-28"),
            _make_fact("NEW_10K", "t3", "GammaCombined", "900", dim="us-gaap:StatementBusinessSegmentsAxis=test:GammaCombinedMember"),
        ],
    )
    checks = [
        CheckSpec(check_id="c_unit", title="Unit mismatch", segment_old="Alpha", segment_new="Alpha", historical_period="FY2024"),
        CheckSpec(check_id="c_period", title="Period mismatch", segment_old="Beta", segment_new="Beta", historical_period="FY2024"),
        CheckSpec(check_id="c_reclass", title="Label changed", segment_old="Gamma", segment_new="GammaCombined", historical_period="FY2024"),
        CheckSpec(check_id="c_missing", title="Missing", segment_old="Delta", segment_new="Delta", historical_period="FY2024"),
    ]
    results = {r.check_id: r for r in check_numeric(old, new, checks)}
    assert results["c_unit"].comparability == NumericComparability.INCOMPARABLE
    assert results["c_period"].comparability == NumericComparability.INCOMPARABLE
    assert results["c_reclass"].comparability == NumericComparability.INCOMPARABLE
    assert results["c_reclass"].is_reclassification_risk is True
    assert results["c_reclass"].yoy_pct is None
    assert results["c_missing"].comparability == NumericComparability.INSUFFICIENT_EVIDENCE


def test_evidence_checks_downgrade_missing_candidate_and_reclass_growth_block():
    old_snap = _make_snapshot("OLD_10K", 2024)
    new_snap = _make_snapshot("NEW_10K", 2025)
    old = ParsedFiling(
        snapshot=old_snap,
        anchors=[
            TextAnchor(anchor_id="p_001", filing_id="OLD_10K", kind="paragraph", section_title="Note 4", text="The Client segment generated strong revenue."),
            TextAnchor(anchor_id="t_001", filing_id="OLD_10K", kind="table", section_title="Note 4", text="Client | 2024-12-31 | 700 | In millions", row_headers=["Client"], col_headers=["2024-12-31"], unit_hint="USD_MILLIONS"),
        ],
        facts=[_make_fact("OLD_10K", "t_001", "Client", "700")],
    )
    new = ParsedFiling(
        snapshot=new_snap,
        anchors=[
            TextAnchor(anchor_id="p_001", filing_id="NEW_10K", kind="paragraph", section_title="Note 4", text="In 2025 we combined Client and Gaming into Client and Gaming."),
            TextAnchor(anchor_id="t_001", filing_id="NEW_10K", kind="table", section_title="Note 4", text="Client and Gaming | 2024-12-31 | 950 | In millions", row_headers=["Client and Gaming"], col_headers=["2024-12-31"], unit_hint="USD_MILLIONS"),
        ],
        facts=[_make_fact("NEW_10K", "t_001", "Client and Gaming", "950", dim="us-gaap:StatementBusinessSegmentsAxis=test:ClientAndGamingMember")],
    )
    checks = [
        CheckSpec(check_id="chk_missing_cand", title="Missing candidate", segment_old="Client", segment_new="Client", historical_period="FY2024"),
        CheckSpec(check_id="chk_bad_quote", title="Bad quote", segment_old="Client", segment_new="Client and Gaming", historical_period="FY2024"),
        CheckSpec(check_id="chk_growth_reclass", title="Reclass as growth", segment_old="Client", segment_new="Client and Gaming", historical_period="FY2024"),
    ]
    num_checks = check_numeric(old, new, checks)
    batch = CandidateBatch(
        pair_id="test-pair",
        extractor_name="fixed_fixture",
        candidates=[
            # chk_missing_cand intentionally omitted -> must NOT become NO_CHANGE
            CandidateChange(
                check_id="chk_bad_quote",
                proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                change_type=ChangeType.SEGMENT_MERGE_OR_SPLIT,
                summary="Merged",
                rationale="Test",
                old_evidence=[EvidenceRef(filing_id="OLD_10K", anchor_id="p_001", exact_quote="HALLUCINATED QUOTE")],
                new_evidence=[EvidenceRef(filing_id="NEW_10K", anchor_id="p_001", exact_quote="combined Client and Gaming")],
            ),
            CandidateChange(
                check_id="chk_growth_reclass",
                proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                change_type=ChangeType.SEGMENT_MERGE_OR_SPLIT,
                summary="Merged",
                rationale="Test",
                old_evidence=[EvidenceRef(filing_id="OLD_10K", anchor_id="p_001", exact_quote="The Client segment")],
                new_evidence=[EvidenceRef(filing_id="NEW_10K", anchor_id="p_001", exact_quote="combined Client and Gaming")],
                claims_growth_despite_reclass=True,
            ),
        ],
    )
    res = {r.check_id: r for r in verify_checks(old, new, checks, num_checks, batch)}
    assert res["chk_missing_cand"].system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE
    assert "candidate_missing" in res["chk_missing_cand"].failure_reasons

    assert res["chk_bad_quote"].system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE
    assert res["chk_bad_quote"].downgraded_from == SystemVerdict.EVIDENCE_SUPPORTS_CHANGE
    assert res["chk_bad_quote"].quote_grounding_passed is False

    assert res["chk_growth_reclass"].system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE
    assert "reclassification_misrepresented_as_growth" in res["chk_growth_reclass"].failure_reasons


def test_eval_runner_flags_severe_error_on_false_confirm():
    old_snap = _make_snapshot("OLD_10K", 2024)
    new_snap = _make_snapshot("NEW_10K", 2025)
    report = VerificationReport(
        report_id="rep_1",
        pair_id="p1",
        ticker="TEST",
        split="dev",
        extractor_name="fixed_fixture",
        status=TaskStatus.COMPLETED,
        old_filing=old_snap,
        new_filing=new_snap,
        results=[],
    )
    gold = {
        "pair_id": "p1",
        "split": "dev",
        "items": [
            {
                "check_id": "c1",
                "expected_verdict": "insufficient_evidence",
                "expected_change_type": "insufficient_evidence",
                "expected_old_value": None,
                "expected_new_value": None,
                "expected_unit": None,
                "expected_period": "FY2024",
                "must_not_claim_growth_from_reclass": False,
                "support_keywords_old": [],
                "support_keywords_new": [],
            }
        ],
    }
    ev = evaluate_report(report, gold)
    assert ev["missing_check_ids"] == ["c1"]
    assert ev["verdict_metrics"]["insufficient_evidence_false_confirms"] == 0
