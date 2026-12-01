from pathlib import Path

import pytest

from filing_diff.evidence_checks import verify_checks
from filing_diff.numeric_checks import check_numeric
from filing_diff.schemas import CandidateBatch, CandidateChange, ChangeType, EvidenceRef, PairSpec, SystemVerdict
from filing_diff.segment_parser import parse_snapshot


@pytest.fixture(scope="module")
def amd_reports():
    path = Path("data/pairs/amd-dev.json")
    if not path.exists():
        pytest.skip("AMD development pair is not installed")
    pair = PairSpec.model_validate_json(path.read_bytes())
    if not all(Path(snap.html_path).exists() for snap in (pair.old_filing, pair.new_filing)):
        pytest.skip("AMD development snapshots are not installed")
    old, new = (parse_snapshot(item) for item in (pair.old_filing, pair.new_filing))
    return pair, old, new, check_numeric(old, new, pair.checks)


def citation(filing, excerpt):
    anchor = next(a for a in filing.anchors if excerpt in a.text)
    return EvidenceRef(filing_id=filing.snapshot.filing_id, anchor_id=anchor.anchor_id, exact_quote=excerpt)


def merge_candidate(pair, old, new):
    return CandidateChange(
        check_id=pair.checks[0].check_id,
        proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
        change_type=ChangeType.SEGMENT_MERGE_OR_SPLIT,
        summary="Segment combination disclosed.",
        rationale="See the two Note 4 disclosures.",
        old_evidence=[citation(old, "the Client segment")],
        new_evidence=[citation(new, "combining the Client and Gaming segments into one reportable segment")],
    )


@pytest.mark.parametrize("mutation,confirmed,grounded", [
    ("none", True, True),
    ("wrong_filing", False, False),
    ("unrelated_quote", False, True),
    ("not_in_quote", False, False),
])
def test_support_requires_both_grounding_and_relevant_content(amd_reports, mutation, confirmed, grounded):
    pair, old, new, numeric = amd_reports
    candidate = merge_candidate(pair, old, new)
    if mutation == "wrong_filing":
        candidate.new_evidence[0].filing_id = old.snapshot.filing_id
    elif mutation == "unrelated_quote":
        candidate.new_evidence = [citation(new, "The Company’s three reportable segments are:")]
    elif mutation == "not_in_quote":
        candidate.new_evidence[0].exact_quote = "fictional change"
    results = verify_checks(old, new, pair.checks, numeric, CandidateBatch(
        pair_id=pair.pair_id, extractor_name="fixed_fixture", candidates=[candidate],
    ))
    assert len(results) == len(pair.checks)
    result = results[0]
    assert result.raw_quote_grounding_passed is grounded
    assert result.evidence_supports_conclusion is confirmed
    expected = SystemVerdict.EVIDENCE_SUPPORTS_CHANGE if confirmed else SystemVerdict.INSUFFICIENT_EVIDENCE
    assert result.system_verdict == expected
    assert all(item.system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE for item in results[1:])


def test_metric_remains_visible_when_extractor_has_no_candidate(amd_reports):
    from filing_diff.schemas import CheckSpec

    pair, old, new, _ = amd_reports
    check = CheckSpec(check_id="no_profit", title="Missing", metric="operating_income")
    result, = verify_checks(old, new, [check], [], CandidateBatch(
        pair_id=pair.pair_id, extractor_name="fixed_fixture",
    ))
    assert result.metric == "operating_income"
    assert result.system_verdict == SystemVerdict.INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize(("new_quote", "claims_growth", "verdict"), [
    ("Games Platform (formerly Games Studio) includes hardware.", False, SystemVerdict.EVIDENCE_SUPPORTS_CHANGE),
    ("Games Platform (formerly Arcade) sells titles from Games Studio.", False, SystemVerdict.INSUFFICIENT_EVIDENCE),
    ("Games Platform (formerly Games Studio) includes hardware.", True, SystemVerdict.INSUFFICIENT_EVIDENCE),
])
def test_formerly_requires_the_actual_old_name_in_the_relation(amd_reports, new_quote, claims_growth, verdict):
    from filing_diff.schemas import CheckSpec, TextAnchor

    pair, old, new, _ = amd_reports
    old_quote = "Games Studio includes consoles and subscription services."
    old = old.model_copy(update={"anchors": [TextAnchor(
        filing_id=old.snapshot.filing_id, anchor_id="rename-old", kind="paragraph",
        section_title=old.note_heading, text=old_quote,
    )]})
    new = new.model_copy(update={"anchors": [TextAnchor(
        filing_id=new.snapshot.filing_id, anchor_id="rename-new", kind="paragraph",
        section_title=new.note_heading, text=new_quote,
    )]})
    check = CheckSpec(check_id="rename", title="Check names",
                      segment_old="Games Studio", segment_new="Games Platform")
    candidate = CandidateChange(
        check_id=check.check_id, proposed_verdict=SystemVerdict.EVIDENCE_SUPPORTS_CHANGE,
        change_type=ChangeType.SEGMENT_RENAME, summary="Name change", rationale="Compare cited names",
        old_evidence=[citation(old, old_quote)], new_evidence=[citation(new, new_quote)],
        claims_growth_despite_reclass=claims_growth,
    )
    result, = verify_checks(old, new, [check], [], CandidateBatch(
        pair_id=pair.pair_id, extractor_name="fixed_fixture", candidates=[candidate],
    ))
    assert result.quote_grounding_passed
    assert result.system_verdict == verdict
    if claims_growth:
        assert "reclassification_misrepresented_as_growth" in result.failure_reasons
