"""Integration tests for end-to-end AMD/NVDA pipeline and Starlette PO Review Workbench."""

from __future__ import annotations

import json
from pathlib import Path

from filing_diff.pipeline import run_pair
from filing_diff.review_store import ReviewStore
from filing_diff.schemas import (
    HumanReviewRecord,
    HumanReviewStatus,
    PairSpec,
    SystemVerdict,
    TaskStatus,
)
from filing_diff.web import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_amd_dev_pipeline_end_to_end():
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="deterministic", base_dir=ROOT)
    assert report.status == TaskStatus.COMPLETED
    by_id = {r.check_id: r for r in report.results}
    assert by_id["amd_chk_02_data_center_no_change"].system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert by_id["amd_chk_02_data_center_no_change"].quote_grounding_passed is True
    assert by_id["amd_chk_03_embedded_no_change"].system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert by_id["amd_chk_05_nonexistent_segment_insufficient"].system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE


def test_llm_mode_fails_explicitly_without_api_key(monkeypatch):
    from filing_diff_verifier.config import settings
    monkeypatch.setattr(settings, "openai_api_key", "")
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="llm", base_dir=ROOT)
    assert report.status == TaskStatus.FAILED
    assert "OPENAI_API_KEY" in (report.error_message or "")


def test_review_workbench_persists_and_exports_traceable_audit(tmp_path: Path):
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="deterministic", base_dir=ROOT)

    rep_dir = tmp_path / "artifacts"
    rep_dir.mkdir()
    (rep_dir / "amd.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    db_path = tmp_path / "reviews.sqlite"

    # Verify Starlette app routes are registered cleanly
    app = create_app(report_dir=rep_dir, db_path=db_path)
    route_paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/reports" in route_paths
    assert "/api/reports/{report_id}/checks/{check_id}/review" in route_paths
    assert "/api/reports/{report_id}/export" in route_paths

    # 1. Save PO reviews (confirm, false_positive, needs_followup) into SQLite
    store = ReviewStore(db_path)
    for cid, status in [
        ("amd_chk_02_data_center_no_change", HumanReviewStatus.CONFIRMED),
        ("amd_chk_03_embedded_no_change", HumanReviewStatus.FALSE_POSITIVE),
        ("amd_chk_05_nonexistent_segment_insufficient", HumanReviewStatus.NEEDS_FOLLOWUP),
    ]:
        store.upsert_review(
            HumanReviewRecord(
                report_id=report.report_id,
                check_id=cid,
                status=status,
                note=f"PO marked {status.value}",
                reviewer="PO",
            )
        )

    # 2. Simulate refresh with a brand new ReviewStore instance pointing to same SQLite DB
    store2 = ReviewStore(db_path)
    reviews = store2.get_reviews(report.report_id)
    assert reviews["amd_chk_02_data_center_no_change"].status == HumanReviewStatus.CONFIRMED
    assert reviews["amd_chk_03_embedded_no_change"].status == HumanReviewStatus.FALSE_POSITIVE
    assert reviews["amd_chk_05_nonexistent_segment_insufficient"].status == HumanReviewStatus.NEEDS_FOLLOWUP

    # 3. Export traceable audit bundle and verify JSON serializability & anchor traceability
    bundle = store2.export_audit_bundle(report)
    json.dumps(bundle)
    assert bundle["report_id"] == report.report_id
    assert bundle["old_filing"]["accession_number"] == "0000002488-25-000012"
    assert bundle["new_filing"]["accession_number"] == "0000002488-26-000018"
    dc_item = next(
        i for i in bundle["items"] if i["check_id"] == "amd_chk_02_data_center_no_change"
    )
    assert dc_item["human_review"]["status"] == "confirmed"
    assert len(dc_item["old_anchors"]) >= 1
    assert len(dc_item["new_anchors"]) >= 1
