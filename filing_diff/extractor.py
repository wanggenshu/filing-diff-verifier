"""Candidate change extractors: OpenAI-compatible LLM, deterministic offline, and plain-text diff baseline."""

from __future__ import annotations

import difflib
import json
import re
from typing import Callable

import httpx

from filing_diff_verifier.config import settings
from .schemas import (
    CandidateBatch,
    CandidateChange,
    ChangeType,
    CheckSpec,
    EvidenceRef,
    NumericCheck,
    NumericComparability,
    ParsedFiling,
    SystemVerdict,
    TextAnchor,
)


def _find_anchor(filing: ParsedFiling, anchor_id: str | None) -> TextAnchor | None:
    if not anchor_id:
        return None
    for anchor in filing.anchors:
        if anchor.anchor_id == anchor_id:
            return anchor
    return None


def _find_paragraph_mentioning(
    filing: ParsedFiling,
    terms: list[str],
    extra_regex: str | None = None,
) -> TextAnchor | None:
    paragraphs = [a for a in filing.anchors if a.kind == "paragraph"]
    for anchor in paragraphs:
        text_cf = anchor.text.casefold()
        if any(t.casefold() in text_cf for t in terms if t):
            if extra_regex is None or re.search(extra_regex, anchor.text, re.I):
                return anchor
    return None


def _fact_evidence(filing: ParsedFiling, fact_id: str | None) -> EvidenceRef | None:
    if not fact_id:
        return None
    fact = next((f for f in filing.facts if f.fact_id == fact_id), None)
    if fact is None:
        return None
    anchor = _find_anchor(filing, fact.anchor_id)
    if anchor is None:
        return None
    return EvidenceRef(
        filing_id=filing.snapshot.filing_id,
        anchor_id=anchor.anchor_id,
        exact_quote=anchor.text,
        row_label=fact.row_label if fact.row_label in anchor.row_headers else None,
        col_header=fact.col_header if fact.col_header in anchor.col_headers else None,
        period_label=fact.period_label,
        unit=fact.unit,
    )


def _find_table_presentation_evidence(
    old: ParsedFiling,
    new: ParsedFiling,
    subject: str,
) -> tuple[TextAnchor, TextAnchor, TextAnchor] | None:
    """Match removed column in main segment table + unallocated reconciliation row in new filing."""
    subj_cf = " ".join(subject.split()).casefold()
    old_col_anchors = [
        a for a in old.anchors
        if a.kind == "table" and len(a.col_headers) >= 2 and not a.row_headers
    ]
    new_col_anchors = [
        a for a in new.anchors
        if a.kind == "table" and len(a.col_headers) >= 2 and not a.row_headers
    ]
    recon_anchors = [
        a for a in new.anchors
        if a.kind == "table"
        and any(re.search(r"\bunallocated\b", r, re.I) for r in a.row_headers)
    ]
    if not recon_anchors:
        return None

    for old_a in old_col_anchors:
        old_cols = {" ".join(c.split()).casefold() for c in old_a.col_headers}
        if subj_cf not in old_cols:
            continue
        for new_a in new_col_anchors:
            new_cols = {" ".join(c.split()).casefold() for c in new_a.col_headers}
            if subj_cf in new_cols:
                continue
            shared_operating = (old_cols & new_cols) - {"total", "consolidated", "all other"}
            if len(shared_operating) >= 2:
                return old_a, new_a, recon_anchors[0]
    return None


def _extract_deterministic(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    pair_id: str,
) -> CandidateBatch:
    """Deterministic offline extractor using parsed anchors & numeric checks (no gold labels)."""
    num_by_id = {nc.check_id: nc for nc in numeric_checks}
    candidates: list[CandidateChange] = []

    for check in checks:
        nc = num_by_id.get(check.check_id)
        old_refs: list[EvidenceRef] = []
        new_refs: list[EvidenceRef] = []
        ref_fact_ids: list[str] = []

        if nc and nc.old_fact_id:
            ev = _fact_evidence(old, nc.old_fact_id)
            if ev:
                old_refs.append(ev)
                ref_fact_ids.append(nc.old_fact_id)
        if nc and nc.new_fact_id:
            ev = _fact_evidence(new, nc.new_fact_id)
            if ev:
                new_refs.append(ev)
                ref_fact_ids.append(nc.new_fact_id)

        # Case 1: Comparable numeric match with delta == 0 -> NO_CHANGE
        if (
            nc is not None
            and nc.comparability == NumericComparability.COMPARABLE
            and nc.delta == 0
            and old_refs
            and new_refs
        ):
            candidates.append(
                CandidateChange(
                    check_id=check.check_id,
                    proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE,
                    change_type=ChangeType.NO_CHANGE,
                    summary=(
                        f"{check.segment_new} ({check.historical_period}) matches across both filings "
                        f"at {nc.old_value} {nc.old_unit}."
                    ),
                    rationale="Deterministic period, unit, scope, and amount match.",
                    referenced_fact_ids=ref_fact_ids,
                    old_evidence=old_refs,
                    new_evidence=new_refs,
                )
            )
            continue

        # Case 2: Comparable numeric mismatch -> COMPARATIVE_VALUE_MISMATCH
        if (
            nc is not None
            and nc.comparability == NumericComparability.COMPARABLE
            and nc.delta is not None
            and nc.delta != 0
            and old_refs
            and new_refs
        ):
            candidates.append(
                CandidateChange(
                    check_id=check.check_id,
                    proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                    change_type=ChangeType.COMPARATIVE_VALUE_MISMATCH,
                    summary=(
                        f"{check.segment_new} ({check.historical_period}) comparative value differs: "
                        f"{nc.old_value} vs {nc.new_value} ({nc.old_unit})."
                    ),
                    rationale="Same historical period reported with different amount; requires review.",
                    referenced_fact_ids=ref_fact_ids,
                    old_evidence=old_refs,
                    new_evidence=new_refs,
                )
            )
            continue

        same_subject = bool(
            check.segment_old
            and check.segment_new
            and check.segment_old.casefold() == check.segment_new.casefold()
        )

        # Case 3a: Same-subject table-structure presentation change (e.g., NVDA All Other removed from main table)
        if same_subject and check.segment_old:
            tbl_match = _find_table_presentation_evidence(old, new, check.segment_old)
            if tbl_match is not None:
                old_col_a, new_col_a, recon_a = tbl_match
                old_ev = list(old_refs) + [
                    EvidenceRef(
                        filing_id=old.snapshot.filing_id,
                        anchor_id=old_col_a.anchor_id,
                        exact_quote=old_col_a.text,
                    )
                ]
                new_ev = list(new_refs) + [
                    EvidenceRef(
                        filing_id=new.snapshot.filing_id,
                        anchor_id=new_col_a.anchor_id,
                        exact_quote=new_col_a.text,
                    ),
                    EvidenceRef(
                        filing_id=new.snapshot.filing_id,
                        anchor_id=recon_a.anchor_id,
                        exact_quote=recon_a.text,
                    ),
                ]
                candidates.append(
                    CandidateChange(
                        check_id=check.check_id,
                        proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                        change_type=ChangeType.PRESENTATION_CHANGE,
                        summary=(
                            f"Table presentation change: {check.segment_old} column removed from main "
                            "segment table and unallocated expenses moved to reconciliation."
                        ),
                        rationale="Full table column headers and reconciliation row confirm presentation change.",
                        referenced_fact_ids=ref_fact_ids,
                        old_evidence=old_ev,
                        new_evidence=new_ev,
                    )
                )
                continue

        # Case 3b: Same-subject narrative presentation change (former standalone segment now separately disclosed subline)
        old_para = _find_paragraph_mentioning(old, [check.segment_old or ""])
        if same_subject and old_para and check.segment_new:
            subline_para = None
            for anchor in new.anchors:
                if anchor.kind != "paragraph":
                    continue
                for sentence in re.split(r"(?<=[.!?])\s+", " ".join(anchor.text.split())):
                    if (
                        re.search(r"(?<!\w)" + re.escape(check.segment_new) + r"(?!\w)", sentence, re.I)
                        and re.search(r"\b(?:do|does|did|will) not (?:qualify|meet)\b", sentence, re.I)
                        and re.search(r"\breportable (?:operating )?segment\b", sentence, re.I)
                        and re.search(r"\bseparately disclos", sentence, re.I)
                    ):
                        subline_para = anchor
                        break
                if subline_para is not None:
                    break
            if subline_para is not None:
                old_ev = list(old_refs) + [
                    EvidenceRef(
                        filing_id=old.snapshot.filing_id,
                        anchor_id=old_para.anchor_id,
                        exact_quote=old_para.text,
                    )
                ]
                new_ev = list(new_refs) + [
                    EvidenceRef(
                        filing_id=new.snapshot.filing_id,
                        anchor_id=subline_para.anchor_id,
                        exact_quote=subline_para.text,
                    )
                ]
                candidates.append(
                    CandidateChange(
                        check_id=check.check_id,
                        proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                        change_type=ChangeType.PRESENTATION_CHANGE,
                        summary=(
                            f"Presentation change: {check.segment_new} no longer qualifies as a standalone "
                            "reportable operating segment but continues to be separately disclosed."
                        ),
                        rationale="Narrative explicitly discloses loss of standalone reportable segment status.",
                        referenced_fact_ids=ref_fact_ids,
                        old_evidence=old_ev,
                        new_evidence=new_ev,
                    )
                )
                continue

        # Case 3c: Cross-subject rename, merge/split, or reclassification (NEVER triggered on same_subject)
        if not same_subject and old_para:
            rename_para = _find_paragraph_mentioning(
                new,
                [check.segment_new or ""],
                extra_regex=r"\b(?:renamed|name changed|formerly)\b",
            )
            merge_para = _find_paragraph_mentioning(
                new,
                [check.segment_new or ""],
                extra_regex=r"\b(?:merged|merging|combined|combining|split)\b",
            )
            reclass_para = _find_paragraph_mentioning(
                new,
                [check.segment_new or ""],
                extra_regex=r"\b(?:reclassified|recast|restated|retrospectively adjusted)\b",
            )
            if rename_para or merge_para or reclass_para:
                chosen_new = rename_para or merge_para or reclass_para
                assert chosen_new is not None
                if rename_para:
                    ctype = ChangeType.SEGMENT_RENAME
                elif merge_para:
                    ctype = ChangeType.SEGMENT_MERGE_OR_SPLIT
                else:
                    ctype = ChangeType.SEGMENT_RECLASSIFICATION_RESTATED
                old_ev = list(old_refs) + [
                    EvidenceRef(
                        filing_id=old.snapshot.filing_id,
                        anchor_id=old_para.anchor_id,
                        exact_quote=old_para.text,
                    )
                ]
                new_ev = list(new_refs) + [
                    EvidenceRef(
                        filing_id=new.snapshot.filing_id,
                        anchor_id=chosen_new.anchor_id,
                        exact_quote=chosen_new.text,
                    )
                ]
                candidates.append(
                    CandidateChange(
                        check_id=check.check_id,
                        proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                        change_type=ctype,
                        summary=f"Segment disclosure change detected: {check.segment_old} -> {check.segment_new}.",
                        rationale="Narrative disclosure in new filing indicates rename, structural, or reclassification change.",
                        referenced_fact_ids=ref_fact_ids,
                        old_evidence=old_ev,
                        new_evidence=new_ev,
                    )
                )
                continue

        # Case 4: Honest abstention (insufficient evidence)
        candidates.append(
            CandidateChange(
                check_id=check.check_id,
                proposed_verdict=SystemVerdict.INSUFFICIENT_EVIDENCE,
                change_type=ChangeType.INSUFFICIENT_EVIDENCE,
                summary=f"Insufficient evidence to verify {check.segment_new or check.check_id}.",
                rationale=nc.reason if nc else "No matching numeric or narrative disclosure found.",
                referenced_fact_ids=ref_fact_ids,
                old_evidence=old_refs,
                new_evidence=new_refs,
            )
        )

    return CandidateBatch(
        pair_id=pair_id,
        extractor_name="deterministic",
        model_name="offline-deterministic-v0.1",
        candidates=candidates,
    )


def _extract_baseline(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    pair_id: str,
) -> CandidateBatch:
    """Naive plain-text diff baseline over segment note paragraphs for eval comparison."""
    old_text = "\n".join(a.text for a in old.anchors if a.kind == "paragraph")
    new_text = "\n".join(a.text for a in new.anchors if a.kind == "paragraph")
    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(), new_text.splitlines(), lineterm="", n=0
        )
    )
    added_text = "\n".join(
        l[1:] for l in diff_lines if l.startswith("+") and not l.startswith("+++")
    )
    removed_text = "\n".join(
        l[1:] for l in diff_lines if l.startswith("-") and not l.startswith("---")
    )

    candidates: list[CandidateChange] = []
    for check in checks:
        seg_old = (check.segment_old or "").casefold()
        seg_new = (check.segment_new or "").casefold()
        old_para = _find_paragraph_mentioning(old, [check.segment_old or ""])
        new_para = _find_paragraph_mentioning(new, [check.segment_new or ""])
        in_diff = (seg_old and seg_old in removed_text.casefold()) or (
            seg_new and seg_new in added_text.casefold()
        )
        old_refs = (
            [EvidenceRef(filing_id=old.snapshot.filing_id, anchor_id=old_para.anchor_id, exact_quote=old_para.text)]
            if old_para
            else []
        )
        new_refs = (
            [EvidenceRef(filing_id=new.snapshot.filing_id, anchor_id=new_para.anchor_id, exact_quote=new_para.text)]
            if new_para
            else []
        )
        if in_diff and old_refs and new_refs:
            ctype = (
                ChangeType.SEGMENT_MERGE_OR_SPLIT
                if seg_old != seg_new
                else ChangeType.PRESENTATION_CHANGE
            )
            candidates.append(
                CandidateChange(
                    check_id=check.check_id,
                    proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
                    change_type=ctype,
                    summary=f"Plain-text diff detected changed lines mentioning {check.segment_new}.",
                    rationale="Unified text diff baseline.",
                    old_evidence=old_refs,
                    new_evidence=new_refs,
                )
            )
        else:
            candidates.append(
                CandidateChange(
                    check_id=check.check_id,
                    proposed_verdict=SystemVerdict.INSUFFICIENT_EVIDENCE,
                    change_type=ChangeType.INSUFFICIENT_EVIDENCE,
                    summary="Plain-text diff baseline found no qualifying text change.",
                    rationale="Unified text diff baseline.",
                    old_evidence=old_refs,
                    new_evidence=new_refs,
                )
            )

    return CandidateBatch(
        pair_id=pair_id,
        extractor_name="baseline",
        model_name="plain-text-diff-baseline",
        candidates=candidates,
    )


def _build_blind_llm_payload(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    pair_id: str,
) -> tuple[dict, dict[str, str]]:
    """Build answer-leak-free LLM input: neutral check IDs, no titles/notes/hints, full anchors."""
    neutral_to_orig: dict[str, str] = {}
    orig_to_neutral: dict[str, str] = {}
    blind_checks = []
    for idx, c in enumerate(checks, 1):
        nid = f"chk_{idx:02d}"
        neutral_to_orig[nid] = c.check_id
        orig_to_neutral[c.check_id] = nid
        blind_checks.append(
            {
                "check_id": nid,
                "segment_old": c.segment_old,
                "segment_new": c.segment_new,
                "old_scope": c.old_scope.value if c.old_scope else None,
                "new_scope": c.new_scope.value if c.new_scope else None,
                "metric": c.metric,
                "historical_period": c.historical_period,
                "requires_dual_period_evidence": c.requires_dual_period_evidence,
            }
        )

    blind_numerics = []
    for nc in numeric_checks:
        d = nc.model_dump(mode="json")
        d["check_id"] = orig_to_neutral.get(nc.check_id, nc.check_id)
        blind_numerics.append(d)

    def _serialize_anchors(anchors: list[TextAnchor]) -> list[dict]:
        return [
            {
                "anchor_id": a.anchor_id,
                "kind": a.kind,
                "row_headers": a.row_headers,
                "col_headers": a.col_headers,
                "unit_hint": a.unit_hint,
                "text": a.text,
            }
            for a in anchors
        ]

    payload = {
        "pair_id": pair_id,
        "old_filing_id": old.snapshot.filing_id,
        "new_filing_id": new.snapshot.filing_id,
        "checks": blind_checks,
        "numeric_checks": blind_numerics,
        "old_anchors": _serialize_anchors(old.anchors),
        "new_anchors": _serialize_anchors(new.anchors),
    }
    return payload, neutral_to_orig


def _extract_llm(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    pair_id: str,
) -> CandidateBatch:
    """OpenAI-compatible LLM semantic extractor (strictly requires API key, zero hint/gold leakage)."""
    if not settings.openai_api_key.strip():
        raise RuntimeError(
            "LLM extractor requires OPENAI_API_KEY in environment or .env "
            "(use --extractor deterministic or --extractor baseline for offline runs)."
        )

    system_prompt = (
        "You are a financial disclosure verification assistant. Compare two adjacent 10-K "
        "Segment Notes using ONLY the provided anchors (including paragraph, table cell, "
        "t_*_columns full column-header, and t_*_reconciliation anchors) and pre-computed "
        "numeric checks. Never invent numbers or compute arithmetic. Every exact_quote MUST "
        "appear verbatim in the cited anchor_id. For table presentation changes where a column "
        "is removed, cite both old and new full column-header anchors and the new reconciliation "
        "anchor. Never claim revenue growth when comparability is incomparable or "
        "is_reclassification_risk is true. Return strict JSON matching CandidateBatch."
    )
    payload, neutral_to_orig = _build_blind_llm_payload(
        old, new, checks, numeric_checks, pair_id
    )

    url = settings.openai_base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": settings.openai_model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    with httpx.Client(timeout=120.0) as client:
        resp = client.post(url, headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    for cand in parsed.get("candidates", []):
        nid = cand.get("check_id")
        if nid in neutral_to_orig:
            cand["check_id"] = neutral_to_orig[nid]
    parsed["pair_id"] = pair_id
    parsed["extractor_name"] = "llm"
    parsed["model_name"] = settings.openai_model
    return CandidateBatch.model_validate(parsed)


def extract_candidates(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    pair_id: str = "",
    mode: str = "deterministic",
    custom_fn: Callable[..., CandidateBatch] | None = None,
) -> CandidateBatch:
    """Dispatch candidate extraction by mode ('deterministic', 'baseline', 'llm', or custom fixture)."""
    if custom_fn is not None:
        return custom_fn(old, new, checks, numeric_checks)
    if mode == "deterministic":
        return _extract_deterministic(old, new, checks, numeric_checks, pair_id)
    if mode == "baseline":
        return _extract_baseline(old, new, checks, numeric_checks, pair_id)
    if mode == "llm":
        return _extract_llm(old, new, checks, numeric_checks, pair_id)
    raise ValueError(f"Unsupported extractor mode: {mode}")
