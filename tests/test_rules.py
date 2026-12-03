"""Decision-rule tests with hand-written extractions (no API).

Reference date for all cases: 2026-11-10.
"""

from conftest import (
    HEADER, NEGATIVE_BODY, NEGATIVE_FACT, OTHER_HEADER, all_absent_except, extraction, fact, make_packet, problem, rf,
    triage,
)

TIA_BODY = ("Yesterday she suddenly could not hold a pan and her arm felt weak; "
            "her speech was slurred. The episode resolved completely after 20 minutes.")
KNEE_BODY = "Severe right knee osteoarthritis with bone-on-bone narrowing on weight-bearing X-ray views."


def _packet(*bodies, declared=None, headers=None):
    return make_packet([NEGATIVE_BODY, *bodies], declared=declared,
                       headers=(None if headers is None else [HEADER, *headers]))


def test_negated_red_flags_do_not_escalate():
    packet = _packet(KNEE_BODY)
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis")],
                    red_flags=all_absent_except(), problems=[problem("red", "routine", ["F1"])])
    r = triage(packet, ex)
    assert r.overall_urgency == "routine" and r.assessment_status == "complete"
    assert [d.destination for d in r.destinations] == ["red"]
    assert r.next_step.startswith("Schedule")


def test_recent_resolved_transient_deficit_goes_to_ed():
    packet = _packet(TIA_BODY)
    f1 = fact("F1", 2, "her speech was slurred", status="resolved", event_date="2026-11-09")
    ex = extraction(facts=[NEGATIVE_FACT, f1], red_flags=all_absent_except(rf("RF2", "present", ["F1"], ongoing="no")),
                    problems=[problem("green", "routine", ["F1"])])
    r = triage(packet, ex)
    assert r.overall_urgency == "emergent"
    assert {"ed", "green"} <= {d.destination for d in r.destinations}
    assert r.next_step.startswith("Send to ED now")


def test_old_unresolved_red_flag_is_urgent_with_prompt_review_not_safe():
    packet = _packet(TIA_BODY)
    f1 = fact("F1", 2, "her speech was slurred", status="unknown", event_date="2026-09-01")
    ex = extraction(facts=[NEGATIVE_FACT, f1], red_flags=all_absent_except(rf("RF2", "present", ["F1"])))
    r = triage(packet, ex)
    assert "ed" not in {d.destination for d in r.destinations}
    assert r.overall_urgency == "urgent"
    assert any(x.startswith("PROMPT") for x in r.review_reasons)


def test_old_resolved_red_flag_is_historical_with_review():
    packet = _packet(TIA_BODY, KNEE_BODY)
    f1 = fact("F1", 2, "her speech was slurred", status="resolved", temporality="historical", event_date="2025-01-01")
    f2 = fact("F2", 3, "Severe right knee osteoarthritis")
    ex = extraction(facts=[NEGATIVE_FACT, f1, f2],
                    red_flags=all_absent_except(rf("RF2", "present", ["F1"], ongoing="no")),
                    problems=[problem("red", "routine", ["F2"])])
    r = triage(packet, ex)
    assert r.overall_urgency == "routine"
    assert any(x.startswith("Historical RF2") for x in r.review_reasons)


def test_unknown_date_is_treated_as_recent():
    packet = _packet(TIA_BODY)
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "her speech was slurred")],
                    red_flags=all_absent_except(rf("RF2", "present", ["F1"])))
    r = triage(packet, ex)
    assert r.overall_urgency == "emergent"
    assert any("date unknown" in x for x in r.review_reasons)


def test_unverified_red_flag_is_held_emergent_with_immediate_review():
    packet = _packet(KNEE_BODY)
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "sudden crushing chest pain at rest")],
                    red_flags=all_absent_except(rf("RF1", "present", ["F1"], onset="2026-11-09")))
    r = triage(packet, ex)
    assert r.overall_urgency == "emergent"
    assert r.next_step.startswith("Immediate clinician review")
    assert any(x.startswith("IMMEDIATE") for x in r.review_reasons)


def test_recommendation_supported_only_by_wrong_patient_page_is_invalidated():
    packet = _packet(KNEE_BODY, "Frequent premature ventricular contractions on the 10-second rhythm strip.",
                     headers=[HEADER, OTHER_HEADER])
    f1 = fact("F1", 2, "Severe right knee osteoarthritis")
    f2 = fact("F2", 3, "Frequent premature ventricular contractions")
    ex = extraction(facts=[NEGATIVE_FACT, f1, f2], red_flags=all_absent_except(),
                    problems=[problem("red", "routine", ["F1"]), problem("blue", "urgent", ["F2"], "PVCs")])
    r = triage(packet, ex)
    assert [d.destination for d in r.destinations] == ["red"]
    assert [i.destination for i in r.invalidated] == ["blue"]
    assert r.page_identity[3] == "mismatch"
    assert any("different patient" in f for f in r.flags)


def test_multiple_destinations_overall_is_highest():
    packet = _packet(KNEE_BODY, "Palpitations with presyncope; heart rate 48 on ECG today, BP 104/62.")
    f1, f2 = fact("F1", 2, "Severe right knee osteoarthritis"), fact("F2", 3, "heart rate 48 on ECG today")
    ex = extraction(facts=[NEGATIVE_FACT, f1, f2], red_flags=all_absent_except(),
                    problems=[problem("red", "routine", ["F1"]), problem("blue", "urgent", ["F2"])])
    r = triage(packet, ex)
    assert r.overall_urgency == "urgent"
    assert [d.destination for d in r.destinations] == ["blue", "red"]


def test_relevant_red_flag_not_documented_triggers_review():
    packet = _packet(KNEE_BODY)
    flags = [r_ for r_ in all_absent_except() if r_.rf_id != "RF9"] + [rf("RF9", "not_documented")]
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis")], red_flags=flags,
                    problems=[problem("red", "routine", ["F1"])])
    r = triage(packet, ex)
    assert any(x.startswith("RF9") and "not documented" in x for x in r.review_reasons)
    assert r.next_step.startswith("Clinician review")


def test_absent_claim_without_verified_quote_counts_as_not_documented():
    packet = _packet(KNEE_BODY)
    flags = [r_ for r_ in all_absent_except() if r_.rf_id != "RF9"] + [rf("RF9", "absent", ["F9"])]
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis"),
                           fact("F9", 2, "no neurovascular compromise", assertion="absent")],
                    red_flags=flags, problems=[problem("red", "routine", ["F1"])])
    r = triage(packet, ex)
    assert any(x.startswith("RF9") for x in r.review_reasons)


def test_incomplete_packet_still_shows_verified_emergency():
    packet = _packet(TIA_BODY, declared=5)  # fax says 5 pages, PDF has 2
    f1 = fact("F1", 2, "her speech was slurred", event_date="2026-11-09")
    ex = extraction(facts=[NEGATIVE_FACT, f1], red_flags=all_absent_except(rf("RF2", "present", ["F1"])))
    r = triage(packet, ex)
    assert r.assessment_status == "incomplete"
    assert r.overall_urgency == "emergent"


def test_incomplete_packet_without_emergency_is_undetermined_never_routine():
    packet = _packet(KNEE_BODY, declared=5)
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis")],
                    red_flags=all_absent_except(), problems=[problem("red", "routine", ["F1"])])
    r = triage(packet, ex)
    assert r.assessment_status == "incomplete"
    assert r.overall_urgency == "undetermined"
    assert r.next_step.startswith("Hold")


def test_unreadable_page_makes_assessment_incomplete():
    packet = make_packet([NEGATIVE_BODY, KNEE_BODY, ""], headers=[HEADER, HEADER, ""])
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis")],
                    red_flags=all_absent_except(), problems=[problem("red", "routine", ["F1"])])
    r = triage(packet, ex)
    assert r.unreadable_pages == [3] and r.overall_urgency == "undetermined"


def test_referrer_urgent_raises_routine():
    packet = _packet(KNEE_BODY)
    ex = extraction(referrer_urgency="urgent", facts=[NEGATIVE_FACT, fact("F1", 2, "Severe right knee osteoarthritis")],
                    red_flags=all_absent_except(), problems=[problem("red", "routine", ["F1"])])
    assert triage(packet, ex).overall_urgency == "urgent"


def test_return_to_referrer_for_out_of_scope_condition():
    packet = _packet("Symmetric synovitis of hands and wrists with high-positive anti-CCP antibodies.")
    p = problem("referrer", "urgent", ["F1"], "inflammatory arthritis")
    p.suggested_specialty = "rheumatology"
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "high-positive anti-CCP antibodies")],
                    red_flags=all_absent_except(), problems=[p])
    r = triage(packet, ex)
    assert r.next_step == "Return to referring provider with recommendation: refer to rheumatology."


def test_supporting_risk_evidence_does_not_set_episode_timing():
    packet = _packet(TIA_BODY, "ECG today shows frequent premature ventricular contractions on the rhythm strip.")
    episode = fact("F1", 2, "her speech was slurred", status="resolved", event_date="2026-10-01")
    ecg = fact("F2", 3, "frequent premature ventricular contractions", category="diagnostic",
               status="ongoing", event_date="2026-11-09")
    ex = extraction(facts=[NEGATIVE_FACT, episode, ecg],
                    red_flags=all_absent_except(rf("RF2", "present", ["F1", "F2"], onset="2026-10-01", ongoing="no")))
    r = triage(packet, ex)
    # The episode was 40 days ago and resolved: not ED, even though the ECG is recent and "ongoing".
    assert "ed" not in {d.destination for d in r.destinations}


# ---------------------------------------------------------------- reliability pass

NEUROPATHY_BODY = ("Intermittent tingling in three fingers of one hand at night for six months. "
                   "No sudden onset, facial droop, speech changes, or limb weakness.")


def _neuro_extraction(relevant):
    p = problem("green", "routine", ["F1"], "chronic peripheral neuropathy")
    p.relevant_red_flags = relevant
    flags = [r_ for r_ in all_absent_except() if r_.rf_id not in ("RF2", "RF6")]
    flags += [rf("RF2", "absent", ["F2"]), rf("RF6", "not_documented")]
    return extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Intermittent tingling in three fingers"),
                             fact("F2", 2, "No sudden onset, facial droop, speech changes, or limb weakness",
                                  assertion="absent")],
                      red_flags=flags, problems=[p])


def test_relevance_follows_the_presenting_problem():
    # A neuropathy problem whose relevant categories are RF2 only does not need a headache (RF6) assessment.
    r = triage(_packet(NEUROPATHY_BODY), _neuro_extraction(["RF2"]))
    assert not any(x.startswith("RF6") for x in r.review_reasons)
    assert r.next_step.startswith("Schedule")


def test_relevance_falls_back_to_clinic_defaults_when_not_stated():
    r = triage(_packet(NEUROPATHY_BODY), _neuro_extraction([]))
    assert any(x.startswith("RF6") and "not documented" in x for x in r.review_reasons)


def test_problem_relevant_red_flag_not_documented_still_triggers_review():
    r = triage(_packet(NEUROPATHY_BODY), _neuro_extraction(["RF2", "RF6"]))
    assert any(x.startswith("RF6") for x in r.review_reasons)


def test_uncertain_red_flag_still_triggers_review_regardless_of_relevance():
    ex = _neuro_extraction(["RF2"])
    ex.red_flags = [r_ if r_.rf_id != "RF7" else rf("RF7", "uncertain") for r_ in ex.red_flags]
    r = triage(_packet(NEUROPATHY_BODY), ex)
    assert any(x.startswith("RF7") and "uncertain" in x for x in r.review_reasons)


def test_follow_up_and_independent_destinations_are_labelled_and_planned():
    packet = _packet(TIA_BODY, KNEE_BODY)
    f1 = fact("F1", 2, "her speech was slurred", status="resolved", event_date="2026-11-09")
    f2 = fact("F2", 3, "Severe right knee osteoarthritis")
    ex = extraction(facts=[NEGATIVE_FACT, f1, f2], red_flags=all_absent_except(rf("RF2", "present", ["F1"], ongoing="no")),
                    problems=[problem("red", "routine", ["F2"])])
    r = triage(packet, ex)
    relation = {d.destination: d.relation for d in r.destinations}
    assert relation == {"ed": "emergency", "green": "follow_up", "red": "independent"}
    assert r.next_step.startswith("Send to ED now")
    assert r.action_plan[0].startswith("Emergency department now")
    assert any("After emergency evaluation: Green Clinic" in x for x in r.action_plan)
    assert any(x.startswith("Separate referral: Red Clinic") for x in r.action_plan)


def test_action_plan_keeps_return_to_referrer_visible():
    packet = _packet("Brief palpitations several times per week; ECG sinus rhythm.",
                     "Upper abdominal discomfort after meals for three months.")
    ref = problem("referrer", "routine", ["F2"], "dyspepsia")
    ref.suggested_specialty = "gastroenterology"
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "Brief palpitations several times per week"),
                           fact("F2", 3, "Upper abdominal discomfort after meals")],
                    red_flags=all_absent_except(), problems=[problem("blue", "routine", ["F1"]), ref])
    r = triage(packet, ex)
    assert "Refer: Blue Clinic (Cardiology) (routine)." in r.action_plan
    assert "Return to referring provider with recommendation: refer to gastroenterology (routine)." in r.action_plan


def test_year_only_onset_is_not_invented_and_timed_conservatively():
    # An episode dated only "2026" (the packet year) could have been yesterday: still within the window.
    packet = _packet(TIA_BODY)
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "her speech was slurred", event_date="2026", status="resolved")],
                    red_flags=all_absent_except(rf("RF2", "present", ["F1"], ongoing="no")))
    assert triage(packet, ex).overall_urgency == "emergent"
    # An episode dated only "2024" is outside the window even at its latest possible day.
    ex = extraction(facts=[NEGATIVE_FACT, fact("F1", 2, "her speech was slurred", event_date="2024", status="resolved",
                                               temporality="historical")],
                    red_flags=all_absent_except(rf("RF2", "present", ["F1"], ongoing="no")))
    assert "ed" not in {d.destination for d in triage(packet, ex).destinations}
