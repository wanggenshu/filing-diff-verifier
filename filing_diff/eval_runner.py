"""Evaluate reports against independently prepared gold labels.

Run:
    python -m filing_diff.eval_runner --report report.json \
        --gold gold.json --out eval.json
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .evidence_checks import normalize_quote, validate_evidence
from .schemas import (
    ChangeType,
    ParsedFiling,
    SystemVerdict,
    TaskStatus,
    VerificationReport,
)

LABELS = [item.value for item in SystemVerdict]
CHANGE = SystemVerdict.EVIDENCE_SUPPORTS_CHANGE.value
NO_CHANGE = SystemVerdict.EVIDENCE_SUPPORTS_NO_CHANGE.value
UNKNOWN = SystemVerdict.INSUFFICIENT_EVIDENCE.value


def _rate(numerator, denominator):
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": numerator / denominator if denominator else None,
    }


_QUALITY_THRESHOLDS = {
    "change_precision": 0.90, "change_recall": 0.80,
    "numeric_coverage": 0.95, "macro_f1": 0.80,
}


def _quality(detection, coverage, macro_f1):
    observed = {
        "change_precision": detection["precision"]["value"],
        "change_recall": detection["recall"]["value"],
        "numeric_coverage": coverage["value"],
        "macro_f1": macro_f1,
    }
    missing = [name for name, value in observed.items() if value is None]
    undefined_reasons = {
        "change_precision": "No changes predicted.",
        "change_recall": "No labelled change events.",
        "numeric_coverage": "No gold items specify expected numeric values.",
        "macro_f1": "At least one of the three verdicts has no gold examples.",
    }
    failed = [name for name, value in observed.items()
              if value is not None and value < _QUALITY_THRESHOLDS[name]]
    return {
        "passed": False if failed else None if missing else True,
        "thresholds": dict(_QUALITY_THRESHOLDS),
        "observed": observed, "undefined_metrics": missing,
        "undefined_reasons": {name: undefined_reasons[name] for name in missing},
        "below_threshold": failed,
    }


def _decimal_equal(actual, expected):
    try:
        a, b = Decimal(str(actual)), Decimal(str(expected))
        return a.is_finite() and b.is_finite() and a == b
    except (InvalidOperation, ValueError, TypeError):
        return False


def _index_unique(items, name):
    grouped = defaultdict(list)
    for item in items:
        key = item["check_id"] if isinstance(item, dict) else item.check_id
        grouped[key].append(item)
    duplicates = [key for key, values in grouped.items() if len(values) > 1]
    if duplicates:
        raise ValueError(f"Duplicate {name} check_id values: {duplicates}")
    return {key: values[0] for key, values in grouped.items()}


def _detection(results, gold):
    expected = {
        key for key, item in gold.items()
        if item["expected_verdict"] == CHANGE
    }
    predicted = {
        key for key, result in results.items()
        if result.system_verdict.value == CHANGE
    }
    # A change of the wrong type counts as both a missed event and a false event.
    true_ids = {
        key for key in expected & predicted
        if results[key].change_type.value == gold[key]["expected_change_type"]
    }
    false_ids = predicted - true_ids
    missed_ids = expected - true_ids
    tp, fp, fn = len(true_ids), len(false_ids), len(missed_ids)
    return {
        "precision": _rate(tp, tp + fp),
        "recall": _rate(tp, tp + fn),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "true_positive_ids": sorted(true_ids),
        "false_positive_ids": sorted(false_ids),
        "false_negative_ids": sorted(missed_ids),
    }


def evaluate_report(
    report: VerificationReport,
    gold_data: dict,
    baseline_report: VerificationReport | None = None,
) -> dict:
    if report.pair_id != gold_data.get("pair_id"):
        raise ValueError("Report and gold pair_id do not match.")
    if report.split != gold_data.get("split"):
        raise ValueError("Report and gold split do not match.")
    gold = _index_unique(gold_data["items"], "gold")
    results = _index_unique(report.results, "report")
    for item in gold.values():
        if item["expected_verdict"] not in LABELS:
            raise ValueError("Unknown gold verdict.")
        ChangeType(item["expected_change_type"])

    old = ParsedFiling(
        snapshot=report.old_filing,
        anchors=report.old_anchors,
        facts=report.old_facts,
    )
    new = ParsedFiling(
        snapshot=report.new_filing,
        anchors=report.new_anchors,
        facts=report.new_facts,
    )
    severe = []
    numeric_errors = []
    grounding_errors = []
    verdict_errors = []
    missing_ids = sorted(set(gold) - set(results))
    unexpected_ids = sorted(set(results) - set(gold))

    def add_severe(code, check_id=None, **detail):
        error = {"code": code, **detail}
        if check_id is not None:
            error["check_id"] = check_id
        if error not in severe:
            severe.append(error)

    if not gold:
        add_severe("empty_gold_set")
    if report.status != TaskStatus.COMPLETED:
        add_severe("report_execution_failed", message=report.error_message)
    if missing_ids:
        add_severe("missing_check_ids", ids=missing_ids)
    if unexpected_ids:
        add_severe("unexpected_check_ids", ids=unexpected_ids)

    expected_facts = 0
    observed_expected = 0
    published_facts = 0
    correct_published = 0
    raw_passes = 0
    verified_passes = 0
    claimed_verified = 0
    keyword_results = []

    # Include unexpected checks in published-number and evidence audits.
    for check_id, result in results.items():
        item = gold.get(check_id)
        left = [
            validate_evidence(value.ref, old)
            for value in result.old_evidence_validations
        ]
        right = [
            validate_evidence(value.ref, new)
            for value in result.new_evidence_validations
        ]
        validations = left + right
        raw_actual = bool(validations) and all(
            value.quote_found and value.filing_matched and value.anchor_found
            for value in validations
        )
        grounded_actual = bool(validations) and all(
            value.error is None for value in validations
        )
        # v0.1 gold checks are audited conservatively as dual-period checks.
        dual_actual = any(v.error is None for v in left) and any(
            v.error is None for v in right
        )
        raw_passes += bool(result.raw_quote_grounding_passed and raw_actual)
        if result.raw_quote_grounding_passed and not raw_actual:
            grounding_errors.append({
                "check_id": check_id,
                "error": "raw_grounding_flag_inconsistent",
            })

        if result.quote_grounding_passed:
            claimed_verified += 1
            verified_passes += bool(grounded_actual and dual_actual)
            if not grounded_actual or not dual_actual:
                grounding_errors.append({
                    "check_id": check_id,
                    "error": "verified_grounding_failed_recheck",
                })
                add_severe("verified_quote_failed_recheck", check_id)

        numeric = result.numeric_check
        if numeric and numeric.comparability.value != "comparable" and (
            numeric.delta is not None or numeric.yoy_pct is not None
        ):
            add_severe("computed_change_without_comparable_scope", check_id)
        expected_metric = (item.get("expected_metric") or item.get("metric")) if item else None
        if expected_metric and (result.metric != expected_metric or numeric and numeric.metric != expected_metric):
            add_severe("wrong_metric", check_id, expected=expected_metric)

        for side, filing in (("old", old), ("new", new)):
            expected_scope = item.get(f"expected_{side}_scope") if item else None
            if expected_scope and numeric and getattr(numeric, f"{side}_value") is not None:
                if getattr(numeric, f"{side}_scope") != expected_scope:
                    add_severe("wrong_reporting_scope", check_id, side=side, expected=expected_scope)
            expected_value = item.get(f"expected_{side}_value") if item else None
            numeric = result.numeric_check
            actual_value = getattr(numeric, f"{side}_value") if numeric else None
            if item and expected_value is not None and actual_value is not None:
                observed_expected += 1

            # Published facts are those attached to a confirmed system result.
            if result.system_verdict.value == UNKNOWN or actual_value is None:
                continue
            published_facts += 1
            errors = []
            if item is None or expected_value is None:
                errors.append("unexpected_numeric_fact")
            else:
                if not _decimal_equal(actual_value, expected_value):
                    errors.append("value_mismatch")
                if getattr(numeric, f"{side}_unit") != item.get("expected_unit"):
                    errors.append("unit_mismatch")
                if getattr(numeric, f"{side}_period") != item.get("expected_period"):
                    errors.append("period_mismatch")

            fact_id = getattr(numeric, f"{side}_fact_id")
            facts = [fact for fact in filing.facts if fact.fact_id == fact_id]
            if len(facts) != 1:
                errors.append("source_fact_missing_or_ambiguous")
            else:
                fact = facts[0]
                if (
                    fact.value != actual_value
                    or fact.metric != numeric.metric
                    or (fact.scope.value != "unknown" and fact.scope != getattr(numeric, f"{side}_scope"))
                    or fact.unit != getattr(numeric, f"{side}_unit")
                    or fact.period_label != getattr(numeric, f"{side}_period")
                    or fact.anchor_id != getattr(numeric, f"{side}_anchor_id")
                    or fact.filing_id != filing.snapshot.filing_id
                ):
                    errors.append("numeric_check_disagrees_with_source_fact")
                side_refs = left if side == "old" else right
                if not any(
                    ref.error is None
                    and ref.ref.anchor_id == fact.anchor_id
                    and normalize_quote(fact.raw_text)
                    and normalize_quote(fact.raw_text)
                    in normalize_quote(ref.ref.exact_quote)
                    for ref in side_refs
                ):
                    errors.append("numeric_fact_not_cited")

            if errors:
                detail = {"side": side, "errors": errors}
                numeric_errors.append({"check_id": check_id, **detail})
                add_severe("verified_numeric_fact_wrong", check_id, **detail)
            else:
                correct_published += 1

        if result.system_verdict.value != UNKNOWN:
            if (
                not grounded_actual
                or not dual_actual
                or not result.quote_grounding_passed
                or not result.evidence_supports_conclusion
            ):
                add_severe("confirmed_without_sufficient_evidence", check_id)

            if (
                result.system_verdict.value == NO_CHANGE
                and (
                    result.numeric_check is None
                    or result.numeric_check.comparability.value != "comparable"
                )
            ):
                add_severe("no_change_without_comparable_numeric_evidence", check_id)

        if (
            "reclassification_misrepresented_as_growth"
            in result.failure_reasons
        ):
            # This is a successfully blocked serious candidate error.
            verdict_errors.append({
                "check_id": check_id,
                "error": "reclassification_growth_candidate_blocked",
            })
            if result.system_verdict.value != UNKNOWN:
                add_severe("reclassification_misrepresented_as_growth", check_id)

        if item and item.get("must_not_claim_growth_from_reclass"):
            text = result.summary + " " + result.rationale
            # Quote prose cannot reliably prove or disprove semantic entailment.
            # Flag growth wording for review rather than accepting it silently.
            if result.system_verdict.value != UNKNOWN and any(
                word in text.casefold()
                for word in ("growth", "grew", "increased", "增长")
            ):
                add_severe("reclassification_misrepresented_as_growth", check_id)

        if item:
            for side, refs in (("old", left), ("new", right)):
                keywords = item.get(f"support_keywords_{side}", [])
                quotes = " ".join(
                    normalize_quote(ref.ref.exact_quote).casefold()
                    for ref in refs if ref.error is None
                )
                keyword_results.append({
                    "check_id": check_id,
                    "side": side,
                    "missing_keywords": [
                        word for word in keywords
                        if normalize_quote(word).casefold() not in quotes
                    ],
                })

    # Coverage includes gold checks entirely absent from the report.
    for item in gold.values():
        expected_facts += sum(
            item.get(f"expected_{side}_value") is not None
            for side in ("old", "new")
        )
    for check_id in missing_ids:
        numeric_errors.append({
            "check_id": check_id,
            "errors": ["registered_check_missing_from_report"],
        })

    matrix = {
        actual: {predicted: 0 for predicted in LABELS}
        for actual in LABELS
    }
    confusion_eligible = 0
    per_class = {}
    for check_id, item in gold.items():
        result = results.get(check_id)
        if result is None:
            verdict_errors.append({
                "check_id": check_id,
                "error": "missing_prediction",
            })
            continue
        expected = item["expected_verdict"]
        predicted = result.system_verdict.value
        matrix[expected][predicted] += 1
        confusion_eligible += 1
        if predicted != expected or (
            result.change_type.value != item["expected_change_type"]
        ):
            verdict_errors.append({
                "check_id": check_id,
                "expected_verdict": expected,
                "actual_verdict": predicted,
                "expected_change_type": item["expected_change_type"],
                "actual_change_type": result.change_type.value,
            })
        if expected == UNKNOWN and predicted != UNKNOWN:
            add_severe("gold_insufficient_evidence_but_confirmed", check_id)

    for label in LABELS:
        tp = matrix[label][label]
        fp = sum(matrix[other][label] for other in LABELS if other != label)
        # Missing predictions count as false negatives, not honest abstentions.
        expected_count = sum(
            item["expected_verdict"] == label for item in gold.values()
        )
        fn = expected_count - tp
        denominator = 2 * tp + fp + fn
        per_class[label] = {
            "tp": tp, "fp": fp, "fn": fn,
            "f1": 2 * tp / denominator if denominator else 0.0,
        }

    detection = _detection(results, gold)
    precision, recall = (detection[key]["value"] for key in ("precision", "recall"))
    detection["quality_target"] = {
        "precision": 0.90,
        "recall": 0.80,
        "met": None if precision is None or recall is None
        else precision >= 0.90 and recall >= 0.80,
    }
    detection["baseline_diff"] = None
    if baseline_report is not None:
        if (
            baseline_report.pair_id != report.pair_id
            or baseline_report.split != report.split
            or baseline_report.old_filing.content_sha256
            != report.old_filing.content_sha256
            or baseline_report.new_filing.content_sha256
            != report.new_filing.content_sha256
        ):
            raise ValueError("Baseline must use the same pair, split and snapshots.")
        if baseline_report.status != TaskStatus.COMPLETED:
            raise ValueError("Cannot compare against a failed baseline run.")
        baseline = _detection(
            _index_unique(baseline_report.results, "baseline"), gold
        )
        detection["baseline_diff"] = {
            "baseline": baseline,
            "tp_delta": detection["tp"] - baseline["tp"],
            "fp_delta": detection["fp"] - baseline["fp"],
            "fn_delta": detection["fn"] - baseline["fn"],
        }
        for metric in ("precision", "recall"):
            current = detection[metric]["value"]
            previous = baseline[metric]["value"]
            detection["baseline_diff"][f"{metric}_delta"] = (
                current - previous
                if current is not None and previous is not None else None
            )

    unknown_count = sum(
        item["expected_verdict"] == UNKNOWN for item in gold.values()
    )
    false_confirms = sum(
        matrix[UNKNOWN][label] for label in LABELS if label != UNKNOWN
    )
    macro_f1 = (
        sum(values["f1"] for values in per_class.values()) / len(LABELS)
        if all(values["tp"] + values["fn"] for values in per_class.values()) else None
    )
    coverage = _rate(observed_expected, expected_facts)
    quality = _quality(detection, coverage, macro_f1)
    return {
        "report_id": report.report_id,
        "pair_id": report.pair_id,
        "split": report.split,
        "extractor_name": report.extractor_name,
        "model_name": report.model_name,
        "sample_count": len(gold),
        "missing_check_ids": missing_ids,
        "unexpected_check_ids": unexpected_ids,
        "numeric_fact_accuracy": {
            "verified_accuracy": _rate(correct_published, published_facts),
            "expected_fact_coverage": coverage,
            "errors": numeric_errors,
        },
        "evidence_grounding": {
            "raw_pass_rate": _rate(raw_passes, len(gold) + len(unexpected_ids)),
            "verified_pass_rate": _rate(verified_passes, claimed_verified),
            "errors": grounding_errors,
            "support_keyword_audit": keyword_results,
        },
        "change_detection": detection,
        "verdict_metrics": {
            "labels": LABELS,
            "confusion_matrix": matrix,
            "confusion_matrix_rows": "gold",
            "confusion_matrix_columns": "prediction",
            "confusion_matrix_evaluated_count": confusion_eligible,
            "missing_prediction_count": len(missing_ids),
            "per_class": per_class,
            "macro_f1": macro_f1,
            "insufficient_evidence_recall": _rate(
                matrix[UNKNOWN][UNKNOWN], unknown_count
            ),
            "insufficient_evidence_false_confirms": false_confirms,
            "errors": verdict_errors,
        },
        "severe_errors": severe,
        "acceptance_passed": not severe,  # v0.1 compatibility
        "safety_passed": not severe,
        "quality_passed": quality["passed"],
        "quality_gate": quality,
    }


def summarize_evaluations(evaluations: list[dict]) -> dict:
    """Pool counts from distinct pairs evaluated with the same extractor/model."""
    if not evaluations:
        raise ValueError("At least one evaluation is required.")
    pair_ids = [item["pair_id"] for item in evaluations]
    if len(set(pair_ids)) != len(pair_ids):
        raise ValueError("Duplicate pair IDs cannot be pooled.")
    modes = {(item["extractor_name"], item.get("model_name")) for item in evaluations}
    if len(modes) != 1:
        raise ValueError("Evaluate each extractor and model in its own summary.")
    extractor_name, model_name = next(iter(modes))
    counts = {key: sum(item["change_detection"][key] for item in evaluations)
              for key in ("tp", "fp", "fn")}
    tp, fp, fn = (counts[key] for key in ("tp", "fp", "fn"))
    detection = {**counts, "precision": _rate(tp, tp + fp), "recall": _rate(tp, tp + fn)}
    matrix = {
        expected: {
            predicted: sum(
                item["verdict_metrics"]["confusion_matrix"][expected][predicted] for item in evaluations
            ) for predicted in LABELS
        } for expected in LABELS
    }
    class_counts = {
        label: {key: sum(item["verdict_metrics"]["per_class"][label][key] for item in evaluations)
                for key in ("tp", "fp", "fn")}
        for label in LABELS
    }
    macro_f1 = None
    if all(count["tp"] + count["fn"] for count in class_counts.values()):
        macro_f1 = sum(
            2 * count["tp"] / (2 * count["tp"] + count["fp"] + count["fn"])
            for count in class_counts.values()
        ) / len(LABELS)
    coverage = _rate(*(
        sum(item["numeric_fact_accuracy"]["expected_fact_coverage"][key] for item in evaluations)
        for key in ("numerator", "denominator")
    ))
    quality = _quality(detection, coverage, macro_f1)
    severe = [{"pair_id": item["pair_id"], **error}
              for item in evaluations for error in item["severe_errors"]]
    return {
        "extractor_name": extractor_name, "model_name": model_name,
        "sample_count": sum(item["sample_count"] for item in evaluations),
        "pairs": [{key: item[key] for key in ("pair_id", "split", "sample_count", "safety_passed", "quality_passed")}
                  for item in evaluations],
        "change_detection": detection,
        "numeric_fact_accuracy": {"expected_fact_coverage": coverage},
        "verdict_metrics": {"labels": LABELS, "confusion_matrix": matrix, "macro_f1": macro_f1,
                            "per_class": class_counts},
        "severe_errors": severe,
        "safety_passed": all(item["safety_passed"] for item in evaluations),
        "quality_passed": quality["passed"],
        "quality_gate": quality,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--summarize", nargs="+", type=Path, metavar="EVAL_JSON")
    parser.add_argument("--strict-quality", action="store_true", help="Return 2 unless quality passes.")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)

    if args.summarize:
        if args.report or args.gold or args.baseline:
            parser.error("--summarize cannot be combined with --report, --gold or --baseline")
        output = summarize_evaluations([
            json.loads(path.read_text(encoding="utf-8-sig")) for path in args.summarize
        ])
    else:
        if not args.report or not args.gold:
            parser.error("--report and --gold are required without --summarize")
        report = VerificationReport.model_validate_json(args.report.read_bytes())
        gold = json.loads(args.gold.read_text(encoding="utf-8-sig"))
        baseline = VerificationReport.model_validate_json(args.baseline.read_bytes()) if args.baseline else None
        output = evaluate_report(report, gold, baseline)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    print(json.dumps({
        "out": str(args.out),
        "sample_count": output["sample_count"],
        "severe_error_count": len(output["severe_errors"]),
        "safety_passed": output["safety_passed"],
        "quality_passed": output["quality_passed"],
    }, ensure_ascii=False))
    if not output["safety_passed"]:
        return 1
    return 2 if args.strict_quality and output["quality_passed"] is not True else 0


if __name__ == "__main__":
    raise SystemExit(main())
