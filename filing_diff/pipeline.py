"""End-to-end verification pipeline connecting parser, numeric checks, extractor, and evidence checks."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Callable

from .evidence_checks import verify_checks
from .extractor import extract_candidates
from .numeric_checks import check_numeric
from .schemas import (
    CandidateBatch,
    PairSpec,
    TaskStatus,
    VerificationReport,
)
from .segment_parser import parse_snapshot


def run_pair(
    pair: PairSpec,
    extractor: str = "deterministic",
    base_dir: Path | None = None,
    custom_extractor: Callable[..., CandidateBatch] | None = None,
) -> VerificationReport:
    """Execute full dual-period verification for a PairSpec.

    Parse / runtime / LLM configuration errors produce TaskStatus.FAILED rather than
    masquerading as INSUFFICIENT_EVIDENCE.
    """
    report_id = f"{pair.pair_id}_{extractor}_{uuid.uuid4().hex[:8]}"
    try:
        old_parsed = parse_snapshot(pair.old_filing, base_dir=base_dir)
        new_parsed = parse_snapshot(pair.new_filing, base_dir=base_dir)
        numeric_results = check_numeric(old_parsed, new_parsed, pair.checks)
        batch = extract_candidates(
            old=old_parsed,
            new=new_parsed,
            checks=pair.checks,
            numeric_checks=numeric_results,
            pair_id=pair.pair_id,
            mode=extractor,
            custom_fn=custom_extractor,
        )
        verified_results = verify_checks(
            old=old_parsed,
            new=new_parsed,
            checks=pair.checks,
            numeric_checks=numeric_results,
            candidates=batch,
        )
        return VerificationReport(
            report_id=report_id,
            pair_id=pair.pair_id,
            ticker=pair.ticker,
            split=pair.split,
            extractor_name=batch.extractor_name,
            model_name=batch.model_name,
            status=TaskStatus.COMPLETED,
            old_filing=pair.old_filing,
            new_filing=pair.new_filing,
            old_anchors=old_parsed.anchors,
            new_anchors=new_parsed.anchors,
            old_facts=old_parsed.facts,
            new_facts=new_parsed.facts,
            numeric_checks=numeric_results,
            results=verified_results,
        )
    except Exception as exc:
        return VerificationReport(
            report_id=report_id,
            pair_id=pair.pair_id,
            ticker=pair.ticker,
            split=pair.split,
            extractor_name=extractor,
            status=TaskStatus.FAILED,
            error_message=f"{type(exc).__name__}: {exc}",
            old_filing=pair.old_filing,
            new_filing=pair.new_filing,
        )
