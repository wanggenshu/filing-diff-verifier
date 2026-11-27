"""SQLite persistence for PO human review decisions, linked by (report_id, check_id)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .schemas import HumanReviewRecord, HumanReviewStatus, VerificationReport


class ReviewStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS human_reviews (
                    report_id TEXT NOT NULL,
                    check_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    reviewer TEXT NOT NULL DEFAULT 'PO',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (report_id, check_id)
                )
                """
            )

    def upsert_review(self, record: HumanReviewRecord) -> HumanReviewRecord:
        now = datetime.now(timezone.utc).isoformat()
        saved = record.model_copy(update={"updated_at": now})
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO human_reviews (report_id, check_id, status, note, reviewer, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id, check_id) DO UPDATE SET
                    status = excluded.status,
                    note = excluded.note,
                    reviewer = excluded.reviewer,
                    updated_at = excluded.updated_at
                """,
                (
                    saved.report_id,
                    saved.check_id,
                    saved.status.value,
                    saved.note,
                    saved.reviewer,
                    saved.updated_at,
                ),
            )
        return saved

    def get_reviews(self, report_id: str) -> dict[str, HumanReviewRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM human_reviews WHERE report_id = ?", (report_id,)
            ).fetchall()
        return {
            row["check_id"]: HumanReviewRecord(
                report_id=row["report_id"],
                check_id=row["check_id"],
                status=HumanReviewStatus(row["status"]),
                note=row["note"],
                reviewer=row["reviewer"],
                updated_at=row["updated_at"],
            )
            for row in rows
        }

    def export_audit_bundle(self, report: VerificationReport) -> dict:
        """Export traceable PO audit record bound to exact report, filings, hashes, and anchors."""
        reviews = self.get_reviews(report.report_id)
        items = []
        for res in report.results:
            rev = reviews.get(
                res.check_id,
                HumanReviewRecord(report_id=report.report_id, check_id=res.check_id),
            )
            items.append(
                {
                    "check_id": res.check_id,
                    "title": res.title,
                    "system_verdict": res.system_verdict.value,
                    "change_type": res.change_type.value,
                    "quote_grounding_passed": res.quote_grounding_passed,
                    "human_review": rev.model_dump(mode="json"),
                    "old_anchors": [
                        {
                            "filing_id": v.ref.filing_id,
                            "anchor_id": v.ref.anchor_id,
                            "exact_quote": v.ref.exact_quote,
                            "valid": v.error is None,
                        }
                        for v in res.old_evidence_validations
                    ],
                    "new_anchors": [
                        {
                            "filing_id": v.ref.filing_id,
                            "anchor_id": v.ref.anchor_id,
                            "exact_quote": v.ref.exact_quote,
                            "valid": v.error is None,
                        }
                        for v in res.new_evidence_validations
                    ],
                }
            )
        return {
            "report_id": report.report_id,
            "pair_id": report.pair_id,
            "ticker": report.ticker,
            "old_filing": {
                "filing_id": report.old_filing.filing_id,
                "accession_number": report.old_filing.accession_number,
                "content_sha256": report.old_filing.content_sha256,
                "source_url": report.old_filing.source_url,
            },
            "new_filing": {
                "filing_id": report.new_filing.filing_id,
                "accession_number": report.new_filing.accession_number,
                "content_sha256": report.new_filing.content_sha256,
                "source_url": report.new_filing.source_url,
            },
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "items": items,
        }
