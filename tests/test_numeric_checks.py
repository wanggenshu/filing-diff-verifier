from pathlib import Path

import pytest

from filing_diff.numeric_checks import check_numeric
from filing_diff.schemas import CheckSpec, NumericComparability, PairSpec
from filing_diff.segment_parser import parse_snapshot


def test_equal_client_revenue_does_not_prove_comparable_reporting_scope():
    path = Path("data/pairs/amd-dev.json")
    if not path.exists():
        pytest.skip("AMD development pair is not installed")
    pair = PairSpec.model_validate_json(path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("AMD development snapshots are not installed")
    old, new = (parse_snapshot(snap) for snap in (pair.old_filing, pair.new_filing))
    checks = [
        CheckSpec(check_id=name, title=name, segment_old=name, segment_new=name,
                  historical_period="FY2024")
        for name in ("Client", "Data Center", "Automotive")
    ]
    client, data_center, unknown = check_numeric(old, new, checks)
    assert client.old_value == client.new_value == 7054
    assert client.comparability == NumericComparability.INCOMPARABLE
    assert client.is_reclassification_risk
    assert client.delta is None
    assert data_center.comparability == NumericComparability.COMPARABLE
    assert data_center.delta == 0
    assert unknown.comparability == NumericComparability.INSUFFICIENT_EVIDENCE


def test_unit_mismatch_does_not_compute_a_delta():
    path = Path("data/pairs/amd-dev.json")
    if not path.exists():
        pytest.skip("AMD development pair is not installed")
    pair = PairSpec.model_validate_json(path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("AMD development snapshots are not installed")
    old, new = (parse_snapshot(snap) for snap in (pair.old_filing, pair.new_filing))
    check = CheckSpec(check_id="units", title="Units", segment_old="Embedded", segment_new="Embedded",
                      historical_period="FY2024")
    facts = [f.model_copy(update={"unit": "USD_THOUSANDS"}) if f.segment == "Embedded" else f
             for f in new.facts]
    result, = check_numeric(old, new.model_copy(update={"facts": facts}), [check])
    assert result.comparability == NumericComparability.INCOMPARABLE
    assert result.delta is None


def test_nvda_operating_totals_are_not_comparable_across_scopes():
    from filing_diff.schemas import FactScope

    pair_path = Path("data/pairs/nvda-holdout.json")
    if not pair_path.exists():
        pytest.skip("NVIDIA development pair is not installed")
    pair = PairSpec.model_validate_json(pair_path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("NVIDIA snapshots are not installed")
    old, new = parse_snapshot(pair.old_filing), parse_snapshot(pair.new_filing)
    excluded = next(fact for fact in old.facts if fact.metric == "operating_income"
                    and fact.segment == "All Other" and fact.period_label == "FY2025")
    assert excluded.value == -6507
    assert excluded.scope == FactScope.UNALLOCATED
    assert excluded.ixbrl_verified
    scope_check = CheckSpec(
        check_id="profit-total", title="Total operating income and segment operating income",
        metric="operating_income", historical_period="FY2025",
        segment_old="Consolidated", segment_new="Total",
        old_scope=FactScope.CONSOLIDATED, new_scope=FactScope.REPORTABLE_SEGMENTS_TOTAL,
    )
    check, = check_numeric(old, new, [scope_check])
    assert (check.old_value, check.new_value) == (81453, 87960)
    assert check.old_scope == FactScope.CONSOLIDATED
    assert check.new_scope == FactScope.REPORTABLE_SEGMENTS_TOTAL
    assert check.comparability == NumericComparability.INCOMPARABLE
    assert check.delta is check.yoy_pct is None


@pytest.mark.parametrize("metric", ["revenue", "operating_income"])
def test_scope_unknown_blocks_comparison_even_for_verified_values(metric):
    from filing_diff.schemas import FactScope

    path = Path("data/pairs/amd-dev.json")
    if not path.exists():
        pytest.skip("AMD development pair is not installed")
    pair = PairSpec.model_validate_json(path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("AMD development snapshots are not installed")
    old, new = (parse_snapshot(snap) for snap in (pair.old_filing, pair.new_filing))
    amended = [
        f.model_copy(update={"scope": FactScope.UNKNOWN})
        if f.segment == "Data Center" and f.metric == metric else f
        for f in new.facts
    ]
    spec = CheckSpec(check_id="unknown", title="Unknown scope", segment_old="Data Center",
                     segment_new="Data Center", historical_period="FY2024", metric=metric)
    check, = check_numeric(old, new.model_copy(update={"facts": amended}), [spec])
    assert check.old_value == check.new_value
    assert check.new_anchor_id
    assert check.new_scope == FactScope.UNKNOWN
    assert check.comparability == NumericComparability.INSUFFICIENT_EVIDENCE
    assert check.delta is check.yoy_pct is None
