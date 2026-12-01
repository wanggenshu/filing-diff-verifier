"""Integration tests for end-to-end AMD/NVDA v0.2 pipeline and Starlette PO Review Workbench."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

from filing_diff.pipeline import run_pair
from filing_diff.schemas import FactScope, NumericComparability, PairSpec, SystemVerdict, TaskStatus
from filing_diff.web import create_app


def _asgi_json(app, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    sent = False
    status_code = 500
    chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")] if body is not None else [],
    }
    coro = app(scope, receive, send)
    try:
        while True:
            coro.send(None)
    except StopIteration:
        pass
    return status_code, json.loads(b"".join(chunks).decode("utf-8"))

ROOT = Path(__file__).resolve().parents[1]


def test_amd_dev_pipeline_end_to_end_revenue_and_negative_operating_income():
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="deterministic", base_dir=ROOT)
    assert report.status == TaskStatus.COMPLETED
    by_id = {r.check_id: r for r in report.results}

    assert by_id["amd_chk_02_data_center_no_change"].system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert by_id["amd_chk_02_data_center_no_change"].quote_grounding_passed is True
    assert by_id["amd_chk_03_embedded_no_change"].system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert by_id["amd_chk_05_nonexistent_segment_insufficient"].system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE

    # v0.2 operating income checks: positive & negative loss sign preserved
    dc_oi = by_id["amd_chk_06_data_center_operating_income"]
    assert dc_oi.metric == "operating_income"
    assert dc_oi.system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert dc_oi.numeric_check is not None
    assert dc_oi.numeric_check.old_value == Decimal("3482")
    assert dc_oi.numeric_check.new_value == Decimal("3482")

    ao_oi = by_id["amd_chk_07_all_other_operating_loss"]
    assert ao_oi.metric == "operating_income"
    assert ao_oi.system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert ao_oi.numeric_check is not None
    assert ao_oi.numeric_check.old_value == Decimal("-4190")
    assert ao_oi.numeric_check.new_value == Decimal("-4190")
    assert ao_oi.numeric_check.old_scope == FactScope.UNALLOCATED


def test_nvda_operating_income_and_scope_mismatch_protection():
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/nvda-holdout.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="deterministic", base_dir=ROOT)
    assert report.status == TaskStatus.COMPLETED
    by_id = {r.check_id: r for r in report.results}

    cn_oi = by_id["nvda_chk_05_compute_networking_operating_income"]
    assert cn_oi.system_verdict == SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
    assert cn_oi.numeric_check is not None
    assert cn_oi.numeric_check.old_value == Decimal("82875")

    scope_chk = by_id["nvda_chk_06_total_vs_consolidated_scope_mismatch"]
    assert scope_chk.system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE
    assert scope_chk.numeric_check is not None
    assert scope_chk.numeric_check.comparability == NumericComparability.INCOMPARABLE
    assert scope_chk.numeric_check.delta is None
    assert scope_chk.numeric_check.old_scope == FactScope.CONSOLIDATED
    assert scope_chk.numeric_check.new_scope == FactScope.REPORTABLE_SEGMENTS_TOTAL


def test_llm_mode_fails_explicitly_without_api_key(monkeypatch):
    from filing_diff_verifier.config import settings
    monkeypatch.setattr(settings, "openai_api_key", "")
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="llm", base_dir=ROOT)
    assert report.status == TaskStatus.FAILED
    assert "OPENAI_API_KEY" in (report.error_message or "")


def test_review_workbench_persists_exports_and_serves_eval_scorecards(tmp_path: Path):
    pair = PairSpec.model_validate_json((ROOT / "data/pairs/amd-dev.json").read_text(encoding="utf-8"))
    report = run_pair(pair, extractor="deterministic", base_dir=ROOT)

    rep_dir = tmp_path / "artifacts"
    rep_dir.mkdir()
    (rep_dir / "amd.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (rep_dir / "amd-eval.json").write_text(
        json.dumps(
            {
                "pair_id": pair.pair_id,
                "split": "dev",
                "sample_count": 7,
                "safety_passed": True,
                "quality_passed": True,
                "severe_errors": [],
            }
        ),
        encoding="utf-8",
    )
    db_path = tmp_path / "reviews.sqlite"

    app = create_app(report_dir=rep_dir, db_path=db_path)
    code, data = _asgi_json(app, "GET", "/api/reports")
    assert code == 200
    assert len(data["reports"]) == 1

    code, eval_data = _asgi_json(app, "GET", "/api/evals")
    assert code == 200
    assert len(eval_data["evals"]) == 1
    assert eval_data["evals"][0]["safety_passed"] is True
    assert eval_data["evals"][0]["quality_passed"] is True

    for cid, status in [
        ("amd_chk_02_data_center_no_change", "confirmed"),
        ("amd_chk_03_embedded_no_change", "false_positive"),
        ("amd_chk_05_nonexistent_segment_insufficient", "needs_followup"),
    ]:
        code, _ = _asgi_json(
            app,
            "POST",
            f"/api/reports/{report.report_id}/checks/{cid}/review",
            {"status": status, "note": f"PO marked {status}", "reviewer": "PO"},
        )
        assert code == 200

    app2 = create_app(report_dir=rep_dir, db_path=db_path)
    code, get_data = _asgi_json(app2, "GET", f"/api/reports/{report.report_id}")
    assert code == 200
    reviews = get_data["reviews"]
    assert reviews["amd_chk_02_data_center_no_change"]["status"] == "confirmed"
    assert reviews["amd_chk_03_embedded_no_change"]["status"] == "false_positive"
    assert reviews["amd_chk_05_nonexistent_segment_insufficient"]["status"] == "needs_followup"

    code, bundle = _asgi_json(app2, "GET", f"/api/reports/{report.report_id}/export")
    assert code == 200
    assert bundle["report_id"] == report.report_id
    assert bundle["old_filing"]["accession_number"] == "0000002488-25-000012"
    assert bundle["new_filing"]["accession_number"] == "0000002488-26-000018"
