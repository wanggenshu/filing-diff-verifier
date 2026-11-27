from pathlib import Path

import pytest

from filing_diff.evidence_checks import verify_checks
from filing_diff.numeric_checks import check_numeric
from filing_diff.schemas import CandidateBatch, CandidateChange, ChangeType, EvidenceRef, PairSpec, SystemVerdict
from filing_diff.segment_parser import parse_snapshot


@pytest.fixture(scope="module")
def presentation_evidence():
    pair = PairSpec.model_validate_json(Path("data/pairs/nvda-holdout.json").read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("NVIDIA report snapshots are not installed")
    old, new = (parse_snapshot(snap) for snap in (pair.old_filing, pair.new_filing))
    check = next(item for item in pair.checks if item.segment_old == "All Other")
    old_columns = next(a for a in old.anchors if a.kind == "table" and len(a.col_headers) >= 3
                       and "All Other" in a.col_headers)
    new_columns = next(a for a in new.anchors if a.kind == "table" and len(a.col_headers) >= 3
                       and "Total" in a.col_headers and "Graphics" in a.col_headers)
    adjustment = next(a for a in new.anchors if "Unallocated operating expenses" in a.row_headers)
    return pair, old, new, check, old_columns, new_columns, adjustment


def _ref(anchor):
    return EvidenceRef(filing_id=anchor.filing_id, anchor_id=anchor.anchor_id, exact_quote=anchor.text)


@pytest.mark.parametrize("include_adjustment", [True, False])
def test_removed_segment_column_requires_matching_tables_and_reconciliation(presentation_evidence, include_adjustment):
    pair, old, new, check, old_cols, new_cols, adjustment = presentation_evidence
    assert "Consolidated" in old_cols.col_headers
    assert "All Other" not in new_cols.col_headers
    candidate = CandidateChange(
        check_id=check.check_id, proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
        change_type=ChangeType.PRESENTATION_CHANGE, summary="Segment presentation changed.",
        rationale="The old column and separate adjustments are cited.",
        old_evidence=[_ref(old_cols)],
        new_evidence=[_ref(new_cols)] + ([_ref(adjustment)] if include_adjustment else []),
    )
    report, = verify_checks(old, new, [check], check_numeric(old, new, [check]), CandidateBatch(
        pair_id=pair.pair_id, extractor_name="fixed_fixture", candidates=[candidate],
    ))
    assert report.quote_grounding_passed
    assert report.evidence_supports_conclusion is include_adjustment
