"""Validate filing evidence and conservatively verify registered checks."""

from __future__ import annotations

import re
from collections import defaultdict

from .schemas import (
    CandidateBatch,
    ChangeType,
    CheckResult,
    CheckSpec,
    EvidenceValidation,
    FactScope,
    NumericCheck,
    NumericComparability,
    ParsedFiling,
    SystemVerdict,
)

CHANGE = SystemVerdict.EVIDENCE_SUPPORTS_CHANGE
NO_CHANGE = SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE
UNKNOWN = SystemVerdict.INSUFFICIENT_EVIDENCE


def normalize_quote(value: str) -> str:
    """Collapse whitespace without changing punctuation, case, or words."""
    return " ".join(value.split())


def validate_evidence(ref, filing: ParsedFiling) -> EvidenceValidation:
    matches = [
        anchor for anchor in filing.anchors
        if anchor.anchor_id == ref.anchor_id
    ]
    anchor = matches[0] if len(matches) == 1 else None
    filing_matched = ref.filing_id == filing.snapshot.filing_id
    anchor_found = anchor is not None
    quote = normalize_quote(ref.exact_quote)
    quote_found = bool(
        anchor and quote and quote in normalize_quote(anchor.text)
    )
    errors = []
    if not filing_matched:
        errors.append("filing_id_mismatch")
    if not anchor_found:
        errors.append("anchor_missing_or_ambiguous")
    elif anchor.filing_id != filing.snapshot.filing_id:
        errors.append("anchor_filing_id_mismatch")
    if not quote_found:
        errors.append("exact_quote_not_found")

    if anchor is not None:
        if ref.row_label is not None and ref.row_label not in anchor.row_headers:
            errors.append("row_label_mismatch")
        if ref.col_header is not None and ref.col_header not in anchor.col_headers:
            errors.append("column_header_mismatch")
        if ref.unit is not None and ref.unit != anchor.unit_hint:
            errors.append("unit_mismatch")
        if ref.period_label is not None and not any(
            fact.anchor_id == ref.anchor_id
            and fact.period_label == ref.period_label
            and fact.filing_id == filing.snapshot.filing_id
            for fact in filing.facts
        ):
            errors.append("period_mismatch")

    return EvidenceValidation(
        ref=ref,
        quote_found=quote_found,
        filing_matched=filing_matched,
        anchor_found=anchor_found,
        error=";".join(errors) if errors else None,
    )


def _valid(item: EvidenceValidation) -> bool:
    return (
        item.quote_found
        and item.filing_matched
        and item.anchor_found
        and item.error is None
    )


def _numeric_supported(numeric, old, new, left, right) -> bool:
    if numeric is None:
        return False
    for side, filing, validations in (
        ("old", old, left), ("new", new, right)
    ):
        fact_id = getattr(numeric, f"{side}_fact_id")
        facts = [fact for fact in filing.facts if fact.fact_id == fact_id]
        if len(facts) != 1:
            return False
        fact = facts[0]
        if (
            fact.filing_id != filing.snapshot.filing_id
            or fact.metric != numeric.metric
            or not fact.ixbrl_verified
            or fact.scope == FactScope.UNKNOWN
            or fact.scope != getattr(numeric, f"{side}_scope")
            or fact.value != getattr(numeric, f"{side}_value")
            or fact.unit != getattr(numeric, f"{side}_unit")
            or fact.period_label != getattr(numeric, f"{side}_period")
            or fact.anchor_id != getattr(numeric, f"{side}_anchor_id")
            or not any(
                _valid(item)
                and item.ref.anchor_id == fact.anchor_id
                and normalize_quote(fact.raw_text)
                and normalize_quote(fact.raw_text)
                in normalize_quote(item.ref.exact_quote)
                for item in validations
            )
        ):
            return False
    return True


def _table_presentation_supported(check, old, new, left, right) -> bool:
    if not check.segment_old or not check.segment_new:
        return False
    subject = normalize_quote(check.segment_old).casefold()
    if subject != normalize_quote(check.segment_new).casefold():
        return False

    def cited_columns(filing, refs):
        cited = {(item.ref.anchor_id, normalize_quote(item.ref.exact_quote))
                 for item in refs if _valid(item)}
        return [
            {normalize_quote(label).casefold() for label in anchor.col_headers}
            for anchor in filing.anchors
            if (anchor.kind == "table" and len(anchor.col_headers) >= 2
                and not anchor.row_headers
                and (anchor.anchor_id, normalize_quote(anchor.text)) in cited)
        ]

    cited_new = {item.ref.anchor_id for item in right if _valid(item)}
    has_reconciliation = any(
        anchor.kind == "table" and anchor.anchor_id in cited_new
        and any(re.search(r"\bunallocated\b", label, re.I) for label in anchor.row_headers)
        and any(item.ref.anchor_id == anchor.anchor_id
                and any(label in item.ref.exact_quote for label in anchor.row_headers)
                for item in right if _valid(item))
        for anchor in new.anchors
    )
    return has_reconciliation and any(
        subject in old_cols and subject not in new_cols
        and len((old_cols & new_cols) - {"total", "consolidated", "all other"}) >= 2
        for old_cols in cited_columns(old, left) for new_cols in cited_columns(new, right)
    )


def _narrative_supported(candidate, check, old, new, left, right) -> bool:
    """A conservative lexical gate, not a semantic entailment proof."""
    patterns = {
        ChangeType.SEGMENT_RENAME:
            r"\b(?:renamed|name changed|formerly)\b",
        ChangeType.SEGMENT_MERGE_OR_SPLIT:
            r"\b(?:merged|merging|combined|combining|split)\b",
        ChangeType.SEGMENT_RECLASSIFICATION_RESTATED:
            r"\b(?:reclassified|recast|restated|retrospectively adjusted)\b",
        ChangeType.PRESENTATION_CHANGE:
            r"\b(?:presentation changed|changed its presentation|"
            r"separately disclose|separately disclosed)\b",
    }
    pattern = patterns.get(candidate.change_type)
    if pattern is None or not check.segment_old or not check.segment_new:
        return False
    same_subject = check.segment_old.casefold() == check.segment_new.casefold()
    if candidate.change_type in {ChangeType.SEGMENT_RENAME, ChangeType.SEGMENT_MERGE_OR_SPLIT} and same_subject:
        return False
    if candidate.change_type == ChangeType.PRESENTATION_CHANGE and same_subject and (
        _table_presentation_supported(check, old, new, left, right)
    ):
        return True

    old_paragraphs = {
        anchor.anchor_id for anchor in old.anchors
        if anchor.kind == "paragraph"
    }
    new_paragraphs = {
        anchor.anchor_id for anchor in new.anchors
        if anchor.kind == "paragraph"
    }

    def mentions(text, subject):
        return bool(re.search(
            r"(?<!\w)" + re.escape(subject) + r"(?!\w)", text, re.I
        ))

    if not any(
        _valid(item)
        and item.ref.anchor_id in old_paragraphs
        and mentions(item.ref.exact_quote, check.segment_old)
        for item in left
    ):
        return False

    if candidate.change_type == ChangeType.PRESENTATION_CHANGE and same_subject:
        # A repeated "separately disclosed" sentence alone does not prove a
        # change. For a former segment, require explicit loss of that status.
        return any(
            mentions(sentence, check.segment_new)
            and re.search(r"\b(?:do|does|did|will) not (?:qualify|meet)\b", sentence, re.I)
            and re.search(r"\breportable (?:operating )?segment\b", sentence, re.I)
            and re.search(r"\bseparately disclos", sentence, re.I)
            for item in right if _valid(item) and item.ref.anchor_id in new_paragraphs
            for sentence in re.split(r"(?<=[.!?])\s+", normalize_quote(item.ref.exact_quote))
        )
    def supports_change(sentence: str) -> bool:
        if not mentions(sentence, check.segment_new) or not re.search(pattern, sentence, re.I):
            return False
        if candidate.change_type != ChangeType.SEGMENT_RENAME:
            return True
        if not mentions(sentence, check.segment_old):
            return False
        # Bind "formerly" to these two names, rather than another changed label.
        if re.search(r"\bformerly\b", sentence, re.I):
            new_name = re.escape(check.segment_new)
            old_name = re.escape(check.segment_old)
            return bool(re.search(
                rf"(?<!\w){new_name}(?:\s*[(,]\s*|\s+)(?:was\s+)?"
                rf"formerly\s+(?:known as\s+)?{old_name}(?!\w)",
                sentence, re.I,
            ))
        return True

    return any(
        supports_change(sentence)
        for item in right
        if _valid(item) and item.ref.anchor_id in new_paragraphs
        for sentence in re.split(
            r"(?<=[.!?])\s+", normalize_quote(item.ref.exact_quote)
        )
    )


def verify_checks(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
    numeric_checks: list[NumericCheck],
    candidates: CandidateBatch,
) -> list[CheckResult]:
    check_ids = [check.check_id for check in checks]
    if len(check_ids) != len(set(check_ids)):
        raise ValueError("Registered check_id values must be unique.")

    numeric_groups = defaultdict(list)
    candidate_groups = defaultdict(list)
    for numeric in numeric_checks:
        numeric_groups[numeric.check_id].append(numeric)
    for candidate in candidates.candidates:
        candidate_groups[candidate.check_id].append(candidate)

    known_ids = {fact.fact_id for fact in old.facts + new.facts}
    results = []

    for check in checks:
        numerics = numeric_groups[check.check_id]
        numeric = numerics[0] if len(numerics) == 1 else None
        proposed = candidate_groups[check.check_id]
        result = CheckResult(
            check_id=check.check_id,
            title=check.title,
            metric=check.metric,
            system_verdict=UNKNOWN,
            change_type=ChangeType.INSUFFICIENT_EVIDENCE,
            summary="Insufficient evidence for this registered check.",
            rationale="",
            numeric_check=numeric,
        )
        if not proposed:
            result.failure_reasons.append("candidate_missing")
            results.append(result)
            continue
        if len(proposed) != 1:
            result.failure_reasons.append("duplicate_candidates")
            results.append(result)
            continue

        candidate = proposed[0]
        left = [
            validate_evidence(ref, old) for ref in candidate.old_evidence
        ]
        right = [
            validate_evidence(ref, new) for ref in candidate.new_evidence
        ]
        result.old_evidence_validations = left
        result.new_evidence_validations = right
        validations = left + right

        # Raw grounding concerns citation identity and quote matching.
        result.raw_quote_grounding_passed = bool(validations) and all(
            item.quote_found and item.filing_matched and item.anchor_found
            for item in validations
        )
        valid_left = any(_valid(item) for item in left)
        valid_right = any(_valid(item) for item in right)
        grounded = bool(validations) and all(_valid(item) for item in validations)

        if not grounded:
            result.failure_reasons.append("citation_validation_failed")
        if check.requires_dual_period_evidence and not (
            valid_left and valid_right
        ):
            result.failure_reasons.append("dual_period_evidence_missing")
        if len(numerics) > 1:
            result.failure_reasons.append("duplicate_numeric_checks")
        if set(candidate.referenced_fact_ids) - known_ids:
            result.failure_reasons.append("unknown_referenced_fact_id")
        if candidate.claims_growth_despite_reclass:
            result.failure_reasons.append(
                "reclassification_misrepresented_as_growth"
            )

        # A grounded claim can still be unsupported by its evidence.
        result.quote_grounding_passed = grounded and (
            not check.requires_dual_period_evidence
            or (valid_left and valid_right)
        )

        if not result.failure_reasons and candidate.proposed_verdict != UNKNOWN:
            supported = False
            numeric_supported = _numeric_supported(
                numeric, old, new, left, right
            )
            comparable = (
                numeric is not None
                and numeric.comparability == NumericComparability.COMPARABLE
            )
            if candidate.proposed_verdict == NO_CHANGE:
                supported = bool(
                    candidate.change_type == ChangeType.NO_CHANGE
                    and comparable
                    and numeric_supported
                    and numeric.old_value == numeric.new_value
                    and numeric.delta == 0
                )
                if not supported:
                    result.failure_reasons.append(
                        "no_change_requires_comparable_cited_numeric_evidence"
                    )
            elif candidate.change_type == ChangeType.COMPARATIVE_VALUE_MISMATCH:
                supported = bool(
                    comparable and numeric_supported
                    and numeric.old_value != numeric.new_value
                    and numeric.delta == numeric.new_value - numeric.old_value
                )
            else:
                supported = _narrative_supported(
                    candidate, check, old, new, left, right
                )

            if supported:
                result.system_verdict = candidate.proposed_verdict
                result.change_type = candidate.change_type
                result.evidence_supports_conclusion = True
                # Use bounded summaries so unrelated model prose is not certified.
                result.summary = (
                    "The checked historical amount and reporting scope match."
                    if candidate.proposed_verdict == NO_CHANGE
                    else f"Evidence supports a candidate {candidate.change_type.value}."
                )
                result.rationale = (
                    "Deterministic numeric and citation checks passed."
                    if candidate.proposed_verdict == NO_CHANGE
                    or candidate.change_type == ChangeType.COMPARATIVE_VALUE_MISMATCH
                    else "Cited narrative passes conservative lexical checks; "
                    "human semantic review is required."
                )
            elif not result.failure_reasons:
                result.failure_reasons.append(
                    "grounded_quotes_do_not_establish_proposed_conclusion"
                )

        if result.system_verdict == UNKNOWN:
            if candidate.proposed_verdict != UNKNOWN:
                result.downgraded_from = candidate.proposed_verdict
            elif not result.failure_reasons:
                result.failure_reasons.append("extractor_reported_insufficient_evidence")
            result.rationale = "; ".join(result.failure_reasons)

        results.append(result)

    return results
