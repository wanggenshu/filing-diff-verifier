import pytest

from filing_diff.eval_runner import evaluate_report
from filing_diff.schemas import (
    ChangeType,
    CheckResult,
    PairSpec,
    SnapshotSpec,
    SystemVerdict,
    VerificationReport,
)


@pytest.fixture
def evaluation_pair():
    filing = SnapshotSpec(
        filing_id="A",
        ticker="TEST",
        company_name="Fixture",
        cik="1",
        accession_number="A",
        fiscal_year=2024,
        fiscal_year_end="2024-12-28",
        filing_date="2025-02-05",
        source_url="https://www.example.com/filing",
        html_path="not-used.htm",
        content_sha256="not-used",
        note_locator={"heading_pattern": "NOTE"},
    )
    return PairSpec(
        pair_id="test",
        ticker="TEST",
        old_filing=filing,
        new_filing=filing.model_copy(update={"filing_id": "B"}),
    )


def test_missing_change_counts_as_miss_and_unsupported_confirmation_is_severe(evaluation_pair):
    pair = evaluation_pair
    report = VerificationReport(
        report_id="report",
        pair_id=pair.pair_id,
        ticker=pair.ticker,
        split=pair.split,
        extractor_name="fixed_fixture",
        old_filing=pair.old_filing,
        new_filing=pair.new_filing,
        results=[
            CheckResult(
                check_id="unsupported",
                title="Unsupported",
                system_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                change_type=ChangeType.SEGMENT_RENAME,
                summary="Rename",
                rationale="Unverified",
            )
        ],
    )
    gold = {
        "pair_id": "test",
        "split": "dev",
        "items": [
            {
                "check_id": "absent",
                "expected_verdict": "evidence_supports_change",
                "expected_change_type": "segment_merge_or_split",
                "expected_old_value": "500",
                "expected_unit": "USD_MILLIONS",
                "expected_period": "FY2024",
            },
            {
                "check_id": "unsupported",
                "expected_verdict": "insufficient_evidence",
                "expected_change_type": "insufficient_evidence",
            },
        ],
    }
    metrics = evaluate_report(report, gold)
    assert metrics["numeric_fact_accuracy"]["expected_fact_coverage"] == {
        "numerator": 0,
        "denominator": 1,
        "value": 0.0,
    }
    assert metrics["change_detection"]["recall"] == {
        "numerator": 0,
        "denominator": 1,
        "value": 0.0,
    }
    assert metrics["verdict_metrics"]["insufficient_evidence_false_confirms"] == 1
    assert metrics["missing_check_ids"] == ["absent"]
    assert metrics["acceptance_passed"] is False
    assert {error["code"] for error in metrics["severe_errors"]} >= {
        "missing_check_ids", "confirmed_without_sufficient_evidence",
        "gold_insufficient_evidence_but_confirmed",
    }
    assert metrics["change_detection"]["quality_target"]["met"] is False


def test_mismatched_pair_cannot_be_scored(evaluation_pair):
    pair = evaluation_pair
    report = VerificationReport(
        report_id="test",
        pair_id=pair.pair_id,
        ticker=pair.ticker,
        split=pair.split,
        extractor_name="fixed_fixture",
        old_filing=pair.old_filing,
        new_filing=pair.new_filing,
    )
    with pytest.raises(ValueError, match="pair_id"):
        evaluate_report(report, {"pair_id": "other", "split": "dev", "items": []})
