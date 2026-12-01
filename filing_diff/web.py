"""Starlette dual-pane PO Review Workbench for VerificationReports & Eval Scorecards (v0.2)."""

from __future__ import annotations

import json
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from filing_diff_verifier.config import settings
from .review_store import ReviewStore
from .schemas import HumanReviewRecord, HumanReviewStatus, VerificationReport

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _load_reports(report_dir: Path) -> dict[str, VerificationReport]:
    reports: dict[str, VerificationReport] = {}
    if not report_dir.is_dir():
        return reports
    for path in sorted(report_dir.glob("*.json")):
        try:
            rep = VerificationReport.model_validate_json(
                path.read_text(encoding="utf-8-sig")
            )
            reports[rep.report_id] = rep
        except Exception:
            continue
    return reports


def _load_eval_artifacts(report_dir: Path) -> list[dict]:
    """Read precomputed eval_runner JSON outputs without recalculating scores."""
    items: list[dict] = []
    if not report_dir.is_dir():
        return items
    for path in sorted(report_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(data, dict) and "safety_passed" in data and "quality_passed" in data:
            items.append({"filename": path.name, **data})
    return items


def create_app(
    report_dir: Path | None = None,
    db_path: Path | None = None,
) -> Starlette:
    rep_dir = Path(report_dir or (settings.data_dir.parent / "artifacts"))
    store = ReviewStore(Path(db_path or settings.db_path))

    async def index(_request: Request) -> Response:
        return FileResponse(STATIC_DIR / "index.html")

    async def list_reports(_request: Request) -> JSONResponse:
        reports = _load_reports(rep_dir)
        payload = [
            {
                "report_id": r.report_id,
                "pair_id": r.pair_id,
                "ticker": r.ticker,
                "split": r.split,
                "extractor_name": r.extractor_name,
                "status": r.status.value,
                "created_at": r.created_at,
                "check_count": len(r.results),
            }
            for r in reports.values()
        ]
        return JSONResponse({"reports": payload})

    async def list_evals(_request: Request) -> JSONResponse:
        return JSONResponse({"evals": _load_eval_artifacts(rep_dir)})

    async def get_report(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        reports = _load_reports(rep_dir)
        report = reports.get(report_id)
        if report is None:
            return JSONResponse({"error": "Report not found"}, status_code=404)
        reviews = store.get_reviews(report_id)
        return JSONResponse(
            {
                "report": report.model_dump(mode="json"),
                "reviews": {k: v.model_dump(mode="json") for k, v in reviews.items()},
            }
        )

    async def save_review(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        check_id = request.path_params["check_id"]
        reports = _load_reports(rep_dir)
        report = reports.get(report_id)
        if report is None:
            return JSONResponse({"error": "Report not found"}, status_code=404)
        if not any(r.check_id == check_id for r in report.results):
            return JSONResponse({"error": "Check not found in report"}, status_code=404)

        body = await request.json()
        try:
            status = HumanReviewStatus(body.get("status", "pending"))
        except ValueError:
            return JSONResponse({"error": "Invalid review status"}, status_code=400)

        saved = store.upsert_review(
            HumanReviewRecord(
                report_id=report_id,
                check_id=check_id,
                status=status,
                note=str(body.get("note", "")),
                reviewer=str(body.get("reviewer", "PO")),
            )
        )
        return JSONResponse({"review": saved.model_dump(mode="json")})

    async def export_report(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        reports = _load_reports(rep_dir)
        report = reports.get(report_id)
        if report is None:
            return JSONResponse({"error": "Report not found"}, status_code=404)
        bundle = store.export_audit_bundle(report)
        return JSONResponse(
            bundle,
            headers={
                "Content-Disposition": f'attachment; filename="{report_id}_audit.json"'
            },
        )

    routes = [
        Route("/", index),
        Route("/api/reports", list_reports),
        Route("/api/evals", list_evals),
        Route("/api/reports/{report_id}", get_report),
        Route("/api/reports/{report_id}/checks/{check_id}/review", save_review, methods=["POST"]),
        Route("/api/reports/{report_id}/export", export_report),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
    return Starlette(routes=routes)
