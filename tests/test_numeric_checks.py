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
