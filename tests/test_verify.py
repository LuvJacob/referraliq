"""Quote verification, citation reassignment, identity and tripwire tests (no API)."""

from conftest import HEADER, OTHER_HEADER, extraction, fact, make_packet, rf

from pipeline.verify import check_identity, find_quote, tripwire_scan, verify_facts

BODY = "Patient reports substernal chest pressure with walking uphill that resolves with rest after five minutes."


def test_find_quote_tolerates_whitespace_line_breaks_hyphens_and_curly_quotes():
    page = "He said “the pain is sub-\nsternal” and   it\nradiates to the jaw."
    assert find_quote('the pain is substernal" and it radiates', page) is not None
    assert find_quote("radiates to the JAW", page) is not None


def test_context_comes_from_the_pdf_text():
    ctx = find_quote("chest pressure", HEADER + BODY)
    assert "walking uphill" in ctx  # surrounding text, not just the quote


def test_quote_not_on_any_page_is_unverified():
    packet = make_packet([BODY, BODY])
    ex = extraction(facts=[fact("F1", 1, "patient denies any chest symptoms")])
    identity, _ = check_identity(packet, ex)
    assert verify_facts(packet, ex, identity)[0].verification == "unverified"


def test_citation_reassigned_only_to_unique_identity_compatible_page():
    packet = make_packet(["Unrelated visit note about seasonal allergies and pollen.", BODY])
    ex = extraction(facts=[fact("F1", 1, "chest pressure with walking uphill")])
    identity, _ = check_identity(packet, ex)
    vf = verify_facts(packet, ex, identity)[0]
    assert vf.verification == "reassigned" and vf.verified_page == 2


def test_citation_found_on_two_other_pages_is_ambiguous():
    packet = make_packet(["Unrelated note about seasonal allergies and pollen counts.", BODY, BODY])
    ex = extraction(facts=[fact("F1", 1, "chest pressure with walking uphill")])
    identity, _ = check_identity(packet, ex)
    assert verify_facts(packet, ex, identity)[0].verification == "ambiguous"


def test_citation_not_reassigned_to_wrong_patient_page():
    packet = make_packet(["Unrelated note about seasonal allergies and pollen.", "Note.", BODY],
                         headers=[HEADER, HEADER, OTHER_HEADER])
    ex = extraction(facts=[fact("F1", 1, "chest pressure with walking uphill")])
    identity, _ = check_identity(packet, ex)
    assert identity[3] == "mismatch"
    assert verify_facts(packet, ex, identity)[0].verification == "unverified"


def test_identity_match_mismatch_and_unverified():
    packet = make_packet([BODY, BODY, BODY], headers=[HEADER, OTHER_HEADER, "Lab report header without identifiers\n"])
    identity, confirmed = check_identity(packet, extraction())
    # Only page 1 carries both name and DOB, so the patient is NOT confirmed (needs two pages).
    assert not confirmed and set(identity.values()) == {"unverified"}

    packet = make_packet([BODY, BODY, BODY, BODY],
                         headers=[HEADER, HEADER, OTHER_HEADER, "Lab report header without identifiers\n"])
    identity, confirmed = check_identity(packet, extraction())
    assert confirmed
    assert identity == {1: "match", 2: "match", 3: "mismatch", 4: "unverified"}


def test_negation_conflict_detected():
    packet = make_packet(["No chest pain at rest was reported by the patient at this visit.", BODY])
    ex = extraction(facts=[fact("F1", 1, "No chest pain at rest", assertion="present")])
    identity, _ = check_identity(packet, ex)
    assert verify_facts(packet, ex, identity)[0].interpretation_conflict


# ---------------------------------------------------------------- tripwire

def _hits(body: str, red_flags, facts=()):
    packet = make_packet([body, "Second page with routine administrative content only here."])
    ex = extraction(red_flags=red_flags, facts=list(facts))
    identity, _ = check_identity(packet, ex)
    return tripwire_scan(packet, ex, identity)


def test_tripwire_fires_when_model_says_not_documented():
    hits = _hits("Her partner noticed that her speech was slurred for twenty minutes.", [rf("RF2", "not_documented")])
    assert [h.rf_id for h in hits] == ["RF2"]


def test_tripwire_ignores_negated_mentions():
    assert _hits("There has been no thunderclap onset and no neck stiffness at all.", [rf("RF6", "not_documented")]) == []


def test_tripwire_ignores_return_precautions():
    assert _hits("Call 911 for fainting or chest pain at rest at any time.", [rf("RF3", "not_documented")]) == []


def test_tripwire_respects_cited_absent_sentence_but_flags_other_mentions():
    absent_quote = "denies slurred speech"
    body = "Patient denies slurred speech today. Yesterday her partner heard slurred speech for a while."
    facts = [fact("F1", 1, absent_quote, assertion="absent")]
    hits = _hits(body, [rf("RF2", "absent", ["F1"])], facts)
    assert len(hits) == 1 and "absent" in hits[0].reason and "Yesterday" in hits[0].sentence


def test_negation_inside_positive_statement_is_not_a_conflict():
    body = "She developed generalized hives without respiratory symptoms after contrast injection."
    packet = make_packet([body, BODY])
    ex = extraction(facts=[fact("F1", 1, "generalized hives without respiratory symptoms", assertion="present")])
    identity, _ = check_identity(packet, ex)
    assert not verify_facts(packet, ex, identity)[0].interpretation_conflict


# ---------------------------------------------------------------- name-only identity

NO_DOB = "Visit note.\n"


def _identity_with_page3(header3: str):
    packet = make_packet([BODY, BODY, BODY], headers=[HEADER, HEADER, header3])
    identity, confirmed = check_identity(packet, extraction())
    assert confirmed
    return identity[3]


def test_explicit_different_name_without_dob_is_mismatch():
    assert _identity_with_page3("PATIENT: Robert Klein\n" + NO_DOB) == "mismatch"
    assert _identity_with_page3("Patient Name: Klein, Robert\n" + NO_DOB) == "mismatch"


def test_ambiguous_names_are_not_excluded():
    assert _identity_with_page3("PATIENT: Jane Smith\n" + NO_DOB) == "unverified"   # shares first name
    assert _identity_with_page3("PATIENT: Klein\n" + NO_DOB) == "unverified"        # single name part
    assert _identity_with_page3("PATIENT: J. Doe\n" + NO_DOB) == "unverified"       # initial + our last name: not excluded, not confirmed


def test_prose_after_patient_word_is_not_a_name_label():
    assert _identity_with_page3("Called the patient: reports feeling better today.\n") == "unverified"


def test_matching_dob_but_different_name_is_not_a_match():
    assert _identity_with_page3("PATIENT: Robert Klein\nDOB: 1980-01-01\n") == "unverified"


def test_page_naming_our_patient_and_another_is_not_excluded():
    header = "PATIENT: Jane Doe\nNAME: Robert Klein (spouse)\n"
    assert _identity_with_page3(header) != "mismatch"


# ---------------------------------------------------------------- negation and dates

def _conflict(quote: str) -> bool:
    packet = make_packet([quote + " Additional routine text to make the page readable.", BODY])
    ex = extraction(facts=[fact("F1", 1, quote, assertion="present")])
    identity, _ = check_identity(packet, ex)
    return verify_facts(packet, ex, identity)[0].interpretation_conflict


def test_statements_about_missing_documentation_are_not_negation_conflicts():
    assert not _conflict("No subsequent assessment is enclosed.")
    assert not _conflict("No emergency assessment documented.")
    assert not _conflict("No imaging report attached.")


def test_clinical_negations_are_still_conflicts():
    assert _conflict("No chest pain at rest.")
    assert _conflict("No fever reported.")
    assert _conflict("No weakness documented.")
    assert _conflict("Denies slurred speech.")


def test_year_only_date_is_never_expanded():
    from pipeline.verify import preserve_date_precision
    assert preserve_date_precision(fact("F", 1, "q", event_date="2024-01-01", date_text="2024")).event_date == "2024"
    assert preserve_date_precision(fact("F", 1, "q", event_date="2024-03-01", date_text="March 2024")).event_date == "2024-03"
    assert preserve_date_precision(fact("F", 1, "q", event_date="2024-05-03", date_text="May 3, 2024")).event_date == "2024-05-03"
    assert preserve_date_precision(fact("F", 1, "q", event_date="2026-11-06", date_text="last Friday")).event_date == "2026-11-06"
