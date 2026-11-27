import hashlib
from pathlib import Path

import pytest

from filing_diff.schemas import PairSpec
from filing_diff.segment_parser import parse_snapshot


@pytest.fixture(scope="module")
def amd_pair():
    path = Path("data/pairs/amd-dev.json")
    if not path.exists():
        pytest.skip("AMD development pair is not installed")
    pair = PairSpec.model_validate_json(path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("AMD development snapshots are not installed")
    return pair


def test_segment_note_reads_tagged_revenue_and_keeps_anchors_stable(amd_pair):
    old = parse_snapshot(amd_pair.old_filing)
    new = parse_snapshot(amd_pair.new_filing)
    assert old.coverage["ixbrl_verified"] == 15
    assert new.coverage["ixbrl_verified"] == 18
    prior = next(f for f in new.facts if f.segment == "Client and Gaming" and f.period_label == "FY2024")
    assert prior.value == 9649
    assert prior.period_end == "2024-12-28"
    anchor = next(a for a in new.anchors if a.anchor_id == prior.anchor_id)
    assert anchor.row_headers == ["Total Client and Gaming"]
    assert anchor.unit_hint == "USD_MILLIONS"
    assert new.model_dump() == parse_snapshot(amd_pair.new_filing).model_dump()


def test_rejects_changed_snapshot_before_using_it(amd_pair, tmp_path):
    original = Path(amd_pair.old_filing.html_path).read_bytes()
    changed = tmp_path / "changed.htm"
    changed.write_bytes(original + b" ")
    assert hashlib.sha256(changed.read_bytes()).hexdigest() != amd_pair.old_filing.content_sha256
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        parse_snapshot(amd_pair.old_filing.model_copy(update={"html_path": str(changed)}))
