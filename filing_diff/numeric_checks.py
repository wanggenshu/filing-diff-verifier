"""Compare historical disclosures with explicit period, unit and scope checks."""

from __future__ import annotations

import re

from .schemas import (
    CheckSpec,
    FactScope,
    NumericCheck,
    NumericComparability,
    NumericFact,
    ParsedFiling,
)


def _key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def _find_fact(
    filing: ParsedFiling,
    segment: str | None,
    metric: str,
    period: str | None,
    scope: FactScope | None,
) -> tuple[NumericFact | None, str]:
    if not segment or not period:
        return None, "A segment and historical fiscal period must be specified."

    matches = [
        fact for fact in filing.facts
        if fact.metric == metric and fact.period_label == period
        and (scope is None or fact.scope == scope)
        and _key(segment) in {_key(fact.segment), _key(fact.row_label), _key(fact.col_header)}
        # Metric row or fiscal period headers aren't subject aliases.
        and (_key(fact.segment) == _key(segment) or _key(segment) in _TOTAL_ALIASES)
    ]
    if not matches:
        return None, f"No fact found for {segment}, {metric}, {period}."

    identities = {
        (
            fact.value,
            fact.scope,
            fact.unit,
            fact.scale,
            fact.period_start,
            fact.period_end,
            fact.ixbrl_dimension_member,
            fact.ixbrl_concept,
            fact.ixbrl_verified,
        )
        for fact in matches
    }
    if len(identities) != 1:
        return None, f"Multiple conflicting facts found for {segment}, {metric}, {period}."

    # Equivalent repeated disclosures resolve deterministically.
    return sorted(matches, key=lambda fact: fact.fact_id)[0], ""


def _dimensions(fact: NumericFact) -> frozenset[tuple[str, str]]:
    encoded = fact.ixbrl_dimension_member or ""
    pairs = []
    for item in encoded.split(";"):
        if "=" not in item:
            continue
        axis, member = item.split("=", 1)
        axis_clean = axis.strip()
        member_clean = member.strip()
        # Standard ASU 2023-07 OperatingSegmentsMember consolidation qualifier
        # on an already-segmented fact does not alter reportable segment identity.
        if (
            axis_clean.rsplit(":", 1)[-1] == "ConsolidationItemsAxis"
            and member_clean.rsplit(":", 1)[-1] == "OperatingSegmentsMember"
        ):
            continue
        pairs.append((axis_clean, member_clean))
    return frozenset(pairs)


_TOTAL_ALIASES = {
    "consolidated", "total", "totalnetrevenue", "totaloperatingincome", "totaloperatingsegments",
}


def _reporting_scope_matches(old: NumericFact, new: NumericFact) -> bool:
    """Require matched segment identity and all disclosed dimensional qualifiers."""
    if _key(old.segment) != _key(new.segment):
        return False
    if _dimensions(old) != _dimensions(new):
        return False
    if not _dimensions(old):
        # Undimensioned consolidated totals are the only allowed empty scope.
        return old.scope in {
            FactScope.CONSOLIDATED, FactScope.REPORTABLE_SEGMENTS_TOTAL, FactScope.UNALLOCATED,
        }
    return True


def _same_duration(old: NumericFact, new: NumericFact) -> bool:
    return bool(
        old.period_start
        and old.period_end
        and old.period_start == new.period_start
        and old.period_end == new.period_end
        and old.period_label == new.period_label
    )


def check_numeric(
    old: ParsedFiling,
    new: ParsedFiling,
    checks: list[CheckSpec],
) -> list[NumericCheck]:
    """Compare the same historical fiscal period as disclosed in two filings.

    delta is a disclosure difference for the same period, never year-on-year
    growth. yoy_pct therefore remains unset.
    """
    if old.snapshot.cik.lstrip("0") != new.snapshot.cik.lstrip("0"):
        raise ValueError("Numeric checks require two filings from the same issuer.")

    check_ids = [check.check_id for check in checks]
    if len(set(check_ids)) != len(check_ids):
        raise ValueError("CheckSpec.check_id values must be unique.")

    output = []
    for check in checks:
        a, a_error = _find_fact(
            old, check.segment_old, check.metric, check.historical_period, check.old_scope,
        )
        b, b_error = _find_fact(
            new, check.segment_new, check.metric, check.historical_period, check.new_scope,
        )

        fields = {}
        for side, fact in (("old", a), ("new", b)):
            if fact is None:
                continue
            fields.update({
                f"{side}_fact_id": fact.fact_id,
                f"{side}_scope": fact.scope,
                f"{side}_value": fact.value,
                f"{side}_unit": fact.unit,
                f"{side}_period": fact.period_label,
                f"{side}_anchor_id": fact.anchor_id,
            })

        status = NumericComparability.INSUFFICIENT_EVIDENCE
        reason = "; ".join(
            text for text in (
                f"Old filing: {a_error}" if a_error else "",
                f"New filing: {b_error}" if b_error else "",
            )
            if text
        )
        reclassification_risk = False

        if a is not None and b is not None:
            label_changed = _key(a.segment) != _key(b.segment)
            verified_contexts = a.ixbrl_verified and b.ixbrl_verified

            old_scope, new_scope = a.scope, b.scope
            if FactScope.UNKNOWN in {old_scope, new_scope}:
                reason = "The reporting scope could not be established from both filings."
            elif a.unit != b.unit or a.scale != b.scale:
                status = NumericComparability.INCOMPARABLE
                reason = (
                    "Displayed currency units or scales differ. "
                    "No automatic conversion was applied."
                )
            elif old_scope != new_scope:
                status = NumericComparability.INCOMPARABLE
                reclassification_risk = True
                reason = f"Reporting scopes differ ({old_scope.value} vs {new_scope.value})."
            elif not verified_contexts:
                details = [
                    f"{side}: {fact.ixbrl_note or 'inline context not verified'}"
                    for side, fact in (("old", a), ("new", b))
                    if not fact.ixbrl_verified
                ]
                reason = (
                    "Reporting scope and duration are not fully verified. "
                    + "; ".join(details)
                )
            elif label_changed:
                status = NumericComparability.INCOMPARABLE
                reclassification_risk = True
                reason = (
                    "The requested segment labels differ. "
                    "A merge, split or rename requires disclosure evidence "
                    "before historical amounts can be compared."
                )
            elif not _same_duration(a, b):
                if (
                    a.period_start and a.period_end
                    and b.period_start and b.period_end
                ):
                    status = NumericComparability.INCOMPARABLE
                    reason = "The disclosed fiscal-period boundaries differ."
                else:
                    reason = "A verified start or end date is missing."
            elif not _reporting_scope_matches(a, b):
                status = NumericComparability.INCOMPARABLE
                reclassification_risk = True
                reason = (
                    "The reporting dimensions differ or do not establish "
                    "the same scope. Equal amounts do not establish "
                    "unchanged segment classification."
                )
            elif a.ixbrl_concept != b.ixbrl_concept:
                reason = (
                    "Inline concepts differ. Semantic equivalence requires "
                    "an explicit reviewed mapping before comparison."
                )
            else:
                status = NumericComparability.COMPARABLE
                fields["delta"] = b.value - a.value
                reason = (
                    "The same historical duration, displayed unit, monetary "
                    "concept and segment dimensions match. Delta measures "
                    "the disclosure difference for that historical period."
                )
                if a.value != b.value:
                    reclassification_risk = True
                    reason += (
                        " The historical amount differs between filings. "
                        "Review the explanatory disclosure to determine "
                        "whether this is reclassification, correction "
                        "or another presentation change."
                    )

        output.append(NumericCheck(
            check_id=check.check_id,
            segment_old=check.segment_old,
            segment_new=check.segment_new,
            metric=check.metric,
            historical_period=check.historical_period,
            comparability=status,
            reason=reason,
            is_reclassification_risk=reclassification_risk,
            **fields,
        ))

    return output
