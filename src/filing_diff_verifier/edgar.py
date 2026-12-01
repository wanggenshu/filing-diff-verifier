"""SEC EDGAR 10-K snapshot fetcher with immutable manifest & SHA-256 hashing."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx

from filing_diff_verifier.config import settings
from filing_diff_verifier.schemas import FilingSnapshot

# Well-known CIKs for Route C v0.1 semiconductor cohort
KNOWN_CIKS: dict[str, str] = {
    "AMD": "0000002488",
    "NVDA": "0001045810",
    "INTC": "0000050863",
    "MSFT": "0000789019",
    "BABA": "0001577552",
    "JD": "0001549802",
    "BIDU": "0001329099",
}


def _sec_headers() -> dict[str, str]:
    return {
        "User-Agent": settings.sec_user_agent,
        "Accept-Encoding": "gzip, deflate",
    }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_manifest(snapshots_dir: Path | None = None) -> dict[str, FilingSnapshot]:
    base = snapshots_dir or settings.snapshots_dir
    manifest_path = base / "manifest.json"
    if not manifest_path.is_file():
        return {}
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {k: FilingSnapshot.model_validate(v) for k, v in raw.items()}


def save_manifest(
    snapshots: dict[str, FilingSnapshot], snapshots_dir: Path | None = None
) -> Path:
    base = snapshots_dir or settings.snapshots_dir
    base.mkdir(parents=True, exist_ok=True)
    manifest_path = base / "manifest.json"
    payload = {k: v.model_dump(mode="json") for k, v in sorted(snapshots.items())}
    manifest_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return manifest_path


def fetch_recent_10k_snapshots(
    ticker: str,
    count: int = 2,
    cik: str | None = None,
    snapshots_dir: Path | None = None,
    form_type: str = "10-K",
) -> list[FilingSnapshot]:
    """Fetch the most recent `count` 10-K or 20-F primary HTML/iXBRL filings from SEC EDGAR."""
    ticker_upper = ticker.upper()
    cik_str = (cik or KNOWN_CIKS.get(ticker_upper, "")).zfill(10)
    if not cik_str.strip("0"):
        raise ValueError(f"Unknown CIK for ticker {ticker_upper}; pass cik explicitly.")

    base = snapshots_dir or settings.snapshots_dir
    base.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(base)

    submissions_url = f"https://data.sec.gov/submissions/CIK{cik_str}.json"
    with httpx.Client(headers=_sec_headers(), timeout=60.0, follow_redirects=True) as client:
        resp = client.get(submissions_url)
        resp.raise_for_status()
        sub = resp.json()

        company_name = sub.get("name", ticker_upper)
        recent = sub["filings"]["recent"]
        forms = recent["form"]
        accessions = recent["accessionNumber"]
        filing_dates = recent["filingDate"]
        report_dates = recent["reportDate"]
        primary_docs = recent["primaryDocument"]

        selected: list[dict[str, Any]] = []
        for idx, form in enumerate(forms):
            if form == form_type:
                selected.append(
                    {
                        "accession": accessions[idx],
                        "filing_date": filing_dates[idx],
                        "report_date": report_dates[idx],
                        "primary_doc": primary_docs[idx],
                    }
                )
                if len(selected) >= count:
                    break

        results: list[FilingSnapshot] = []
        cik_int = str(int(cik_str))
        form_tag = form_type.replace("-", "")

        for item in selected:
            report_date = item["report_date"] or item["filing_date"]
            fiscal_year = int(report_date[:4])
            snapshot_id = f"{ticker_upper}_FY{fiscal_year}_{form_tag}"
            acc_nodash = item["accession"].replace("-", "")
            source_url = (
                f"https://www.sec.gov/Archives/edgar/data/"
                f"{cik_int}/{acc_nodash}/{item['primary_doc']}"
            )
            local_file = base / f"{snapshot_id}.htm"

            if snapshot_id in manifest and local_file.is_file():
                results.append(manifest[snapshot_id])
                continue

            time.sleep(0.25)  # Respect SEC fair-access rate limit (<10 req/sec)
            doc_resp = client.get(source_url)
            doc_resp.raise_for_status()
            raw_bytes = doc_resp.content
            local_file.write_bytes(raw_bytes)

            snap = FilingSnapshot(
                snapshot_id=snapshot_id,
                ticker=ticker_upper,
                company_name=company_name,
                cik=cik_str,
                accession_number=item["accession"],
                form_type=form_type,
                fiscal_year=fiscal_year,
                fiscal_year_end=report_date,
                filing_date=item["filing_date"],
                source_url=source_url,
                local_html_path=str(local_file),
                content_sha256=_sha256_bytes(raw_bytes),
            )
            manifest[snapshot_id] = snap
            results.append(snap)

    save_manifest(manifest, base)
    # Return chronologically (oldest -> newest)
    results.sort(key=lambda s: s.fiscal_year_end)
    return results
