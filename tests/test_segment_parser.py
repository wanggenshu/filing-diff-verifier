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


def test_operating_income_preserves_parentheses_and_inline_negative(amd_pair):
    from filing_diff.schemas import FactScope

    old = parse_snapshot(amd_pair.old_filing)
    fact = next(
        item for item in old.facts
        if item.metric == "operating_income" and item.segment == "Client" and item.period_label == "FY2023"
    )
    assert fact.value == -46
    assert fact.sign == -1
    assert fact.ixbrl_verified
    assert fact.scope == FactScope.REPORTABLE_SEGMENT
    assert "(" in fact.raw_text and ")" in fact.raw_text


def test_segment_heading_followed_by_metric_rows(tmp_path, amd_pair):
    html = b"""<html><body>
      <div>Note 4 - Segment Reporting</div>
      <table>
       <tr><td>(In millions)</td><td></td><td></td></tr>
       <tr><td>Year Ended December 28,</td><td>2024</td><td>2023</td></tr>
       <tr><td>Client</td><td></td><td></td></tr>
       <tr><td>Revenue</td><td>100</td><td>200</td></tr>
       <tr><td>Operating income (loss)</td><td>(46)</td><td>12</td></tr>
       <tr><td>Gaming</td><td></td><td></td></tr>
       <tr><td>Revenue</td><td>&#8212;</td><td>-</td></tr>
       <tr><td>Operating income</td><td>23</td><td>26</td></tr>
      </table>
      <div>Note 5 - Next section</div>
    </body></html>"""
    snapshot = tmp_path / "segment-block.html"
    snapshot.write_bytes(html)
    spec = amd_pair.old_filing.model_copy(update={
        "html_path": str(snapshot),
        "content_sha256": hashlib.sha256(html).hexdigest(),
        "note_locator": amd_pair.old_filing.note_locator.model_copy(update={"table_keywords": ["Revenue"]}),
    })
    parsed = parse_snapshot(spec)
    assert {(f.segment, f.metric, f.period_label, int(f.value)) for f in parsed.facts} == {
        ("Client", "revenue", "FY2024", 100), ("Client", "revenue", "FY2023", 200),
        ("Client", "operating_income", "FY2024", -46), ("Client", "operating_income", "FY2023", 12),
        ("Gaming", "operating_income", "FY2024", 23), ("Gaming", "operating_income", "FY2023", 26),
    }
    assert not any(fact.ixbrl_verified for fact in parsed.facts)
