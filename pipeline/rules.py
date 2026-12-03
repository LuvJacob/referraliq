"""Step 4: deterministic decision rules (implements RUBRIC.md section C).

The model proposes problems, destinations and urgencies. This module:
- applies the red-flag safety floor (can add the ED and raise urgency, never lower it),
- revalidates every proposal against evidence that survived verification,
- collects clinician-review triggers,
- reports assessment completeness separately from clinical urgency.

RED_FLAG_RULES IDs must match RUBRIC.md C1 (enforced by tests/test_rubric_consistency.py).
Time windows are prototype heuristics, not validated clinical thresholds.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date

from .models import (
    DESTINATION_LABELS, URGENCY_RANK, DestinationDecision, EmergencyFinding, IdentityStatus,
    InvalidatedRecommendation, LLMExtraction, RedFlagAssessment, TriageResult, TripwireHit, VerifiedFact,
)
from .pdf_reader import Packet


@dataclass(frozen=True)
class RedFlagRule:
    name: str
    window_days: int  # prototype heuristic; "current" categories use 2 days
    follow_up: str  # clinic for follow-up after emergency evaluation


RED_FLAG_RULES: dict[str, RedFlagRule] = {
    "RF1": RedFlagRule("Possible acute coronary syndrome", 7, "blue"),
    "RF2": RedFlagRule("Possible stroke / TIA", 7, "green"),
    "RF3": RedFlagRule("High-risk syncope", 30, "blue"),
    "RF4": RedFlagRule("Unstable rhythm / hemodynamics", 2, "blue"),
    "RF5": RedFlagRule("Acute heart failure / hypoxia", 2, "blue"),
    "RF6": RedFlagRule("Dangerous headache", 7, "green"),
    "RF7": RedFlagRule("Seizure / altered consciousness", 7, "green"),
    "RF8": RedFlagRule("Spinal cord / cauda equina", 2, "green"),
    "RF9": RedFlagRule("Orthopedic emergency", 2, "red"),
}

# Conservative fallback: red-flag categories checked for a clinic's problem when the model did not say which
# categories are relevant to that specific presenting problem (RUBRIC B6: "relevant to the complaint").
RELEVANT_RED_FLAGS: dict[str, list[str]] = {"blue": ["RF1", "RF3", "RF4"], "green": ["RF2", "RF6"], "red": ["RF9"]}


def parse_date(value: str | None) -> date | None:
    """A full YYYY-MM-DD date, else None."""
    try:
        return date.fromisoformat(value) if value and len(value) == 10 else None
    except ValueError:
        return None


def latest_possible_date(value: str | None, reference: date | None = None) -> date | None:
    """The latest day a YYYY-MM-DD, YYYY-MM or YYYY date could mean, capped at the reference date.

    Used only for red-flag timing: reading a partial date as late as possible keeps the
    safe-side assumption that an episode may have been recent. No day or month is invented
    for display; this value is never stored."""
    if not value:
        return None
    if full := parse_date(value):
        return full
    m = re.fullmatch(r"(\d{4})(?:-(\d{2}))?", value.strip())
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2) or 12)
    if not 1 <= month <= 12:
        return None
    latest = date(year, month, calendar.monthrange(year, month)[1])
    return min(latest, reference) if reference else latest


# ---------------------------------------------------------------------------
# Red flags
# ---------------------------------------------------------------------------


def evaluate_red_flag(rf: RedFlagAssessment, facts: dict[str, VerifiedFact], reference: date | None) -> EmergencyFinding:
    """Decide what a 'present' red flag means, using verified evidence and timing (RUBRIC C2)."""
    rule = RED_FLAG_RULES[rf.rf_id]
    support = [facts[fid] for fid in rf.fact_ids if fid in facts and facts[fid].usable]
    ids = [vf.fact.id for vf in support]

    if not support:
        return EmergencyFinding(
            rf_id=rf.rf_id, name=rule.name, verified=False, decision="emergent", fact_ids=rf.fact_ids,
            explanation="Reported by the model, but no supporting quote could be verified on this patient's pages. "
                        "Held at emergent until a clinician confirms or rules it out.",
        )

    # Episode timing comes from symptom/red-flag facts only. Supporting risk evidence (an ECG,
    # family history) is not an episode. The latest episode date is used (safe side).
    episodes = [vf for vf in support if vf.fact.category in ("symptom", "red_flag")]
    dates = [d for d in [latest_possible_date(rf.onset_date, reference)]
             + [latest_possible_date(vf.fact.event_date, reference) for vf in episodes] if d]
    onset = max(dates) if dates else None
    ongoing = rf.ongoing == "yes" or (rf.ongoing == "unknown" and any(vf.fact.status == "ongoing" for vf in episodes))

    if onset is None or reference is None:
        return EmergencyFinding(rf_id=rf.rf_id, name=rule.name, verified=True, decision="emergent", fact_ids=ids,
                                explanation="Date of the episode is unknown, so it is treated as recent (safe-side default).")
    days = (reference - onset).days
    if ongoing or days <= rule.window_days:
        timing = f"Most recent episode {days} day(s) before the packet date"
        timing += " and documented as ongoing" if ongoing else f"; within the {rule.window_days}-day prototype window"
        return EmergencyFinding(rf_id=rf.rf_id, name=rule.name, verified=True, decision="emergent", fact_ids=ids,
                                explanation=f"{timing}.")
    resolved = rf.ongoing == "no" and all(vf.fact.status == "resolved" for vf in support)
    if resolved:
        return EmergencyFinding(rf_id=rf.rf_id, name=rule.name, verified=True, decision="historical_review", fact_ids=ids,
                                explanation=f"Documented as resolved, {days} days before the packet date (outside the window).")
    return EmergencyFinding(rf_id=rf.rf_id, name=rule.name, verified=True, decision="urgent_review", fact_ids=ids,
                            explanation=f"{days} days before the packet date (outside the window) and not documented as "
                                        "resolved. An old finding is not assumed safe.")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _add_destination(dests: dict[str, DestinationDecision], destination: str, urgency: str, reason: str,
                     fact_ids: list[str], source: str, specialty: str | None = None,
                     relation: str = "independent") -> None:
    if destination == "ed":
        relation = "emergency"
    current = dests.get(destination)
    if current is None:
        dests[destination] = DestinationDecision(destination=destination, urgency=urgency, rationale=[reason],
                                                 fact_ids=list(fact_ids), source=source, suggested_specialty=specialty,
                                                 relation=relation)
        return
    if relation == "follow_up":
        current.relation = "follow_up"  # linked to an emergency finding, even if also requested separately
    if URGENCY_RANK[urgency] > URGENCY_RANK[current.urgency]:
        current.urgency = urgency
    current.rationale.append(reason)
    current.fact_ids += [f for f in fact_ids if f not in current.fact_ids]
    current.suggested_specialty = current.suggested_specialty or specialty
    if source == "rule":
        current.source = "rule"


def action_plan(destinations: list[DestinationDecision]) -> list[str]:
    """Every destination as an action, emergency first, so secondary referrals stay visible."""
    has_ed = any(d.destination == "ed" for d in destinations)
    order = {"emergency": 0, "follow_up": 1, "independent": 2}
    steps = []
    for d in sorted(destinations, key=lambda d: (order[d.relation], d.destination == "referrer",
                                                 -URGENCY_RANK[d.urgency])):
        label = DESTINATION_LABELS[d.destination]
        if d.relation == "emergency":
            steps.append("Emergency department now: emergency evaluation comes first.")
        elif d.destination == "referrer":
            specialty = d.suggested_specialty or "an appropriate specialty"
            steps.append(f"Return to referring provider with recommendation: refer to {specialty} ({d.urgency}).")
        elif d.relation == "follow_up":
            steps.append(f"After emergency evaluation: {label} follow-up ({d.urgency}).")
        else:
            steps.append(f"{'Separate referral' if has_ed else 'Refer'}: {label} ({d.urgency}).")
    return steps


def _reference_date(extraction: LLMExtraction, facts: list[VerifiedFact], flags: list[str]) -> date | None:
    ref = parse_date(extraction.reference_date)
    if ref:
        return ref
    dated = [d for d in (parse_date(vf.fact.event_date) for vf in facts if vf.usable) if d]
    if dated:
        flags.append("Packet date not found; using the newest dated fact as the reference date.")
        return max(dated)
    flags.append("No packet or document dates found; all event timing is treated as unknown.")
    return None


# ---------------------------------------------------------------------------
# Main decision
# ---------------------------------------------------------------------------


def decide(packet: Packet, extraction: LLMExtraction, facts: list[VerifiedFact], identity: dict[int, IdentityStatus],
           patient_confirmed: bool, tripwire: list[TripwireHit]) -> TriageResult:
    review: list[str] = []
    flags: list[str] = [f"{f.type}: {f.detail}" + (f" (p.{', '.join(map(str, f.pages))})" if f.pages else "")
                        for f in extraction.flags]
    facts_by_id = {vf.fact.id: vf for vf in facts}
    usable_ids = {fid for fid, vf in facts_by_id.items() if vf.usable}
    reference = _reference_date(extraction, facts, flags)
    dests: dict[str, DestinationDecision] = {}

    for page, status in identity.items():
        if status == "mismatch":
            flags.append(f"Page {page} belongs to a different patient: excluded from the decision (privacy issue).")

    # 1. Red-flag checklist -> safety floor
    emergencies: list[EmergencyFinding] = []
    effective_state: dict[str, str] = {}
    assessed = {rf.rf_id: rf for rf in extraction.red_flags}
    for rf_id, rule in RED_FLAG_RULES.items():
        rf = assessed.get(rf_id)
        if rf is None:
            effective_state[rf_id] = "not_documented"
            review.append(f"{rf_id} ({rule.name}) was not assessed by the model.")
            continue
        state = rf.state
        if state == "absent" and not any(fid in usable_ids for fid in rf.fact_ids):
            state = "not_documented"  # an 'absent' claim needs its own verified quote
        effective_state[rf_id] = state
        if state == "uncertain":
            review.append(f"{rf_id} ({rule.name}) is uncertain in the documentation: {rf.note or 'see evidence'}.")
        if state != "present":
            continue

        finding = evaluate_red_flag(rf, facts_by_id, reference)
        emergencies.append(finding)
        label = f"{rf_id} {rule.name}: {finding.explanation}"
        if finding.decision == "emergent":
            _add_destination(dests, "ed", "emergent", label, finding.fact_ids, "rule")
            _add_destination(dests, rule.follow_up, "urgent", f"Follow-up after emergency evaluation ({rule.name}).",
                             finding.fact_ids, "rule", relation="follow_up")
            if not finding.verified:
                review.append(f"IMMEDIATE: {rf_id} {rule.name} reported but evidence could not be verified.")
            elif reference is None or not any(facts_by_id[f].fact.event_date for f in finding.fact_ids):
                review.append(f"{rf_id} {rule.name}: episode date unknown; confirm timing.")
        elif finding.decision == "urgent_review":
            _add_destination(dests, rule.follow_up, "urgent", label, finding.fact_ids, "rule")
            review.append(f"PROMPT: {label}")
        else:
            review.append(f"Historical {label}")

    # 2. Revalidate model-proposed problems against surviving evidence (RUBRIC C7)
    invalidated: list[InvalidatedRecommendation] = []
    model_ed_supported = False
    problems_by_dest: dict[str, list] = {}
    for problem in extraction.problems:
        support = [fid for fid in problem.fact_ids if fid in usable_ids]
        if not support:
            invalidated.append(InvalidatedRecommendation(
                destination=problem.destination, urgency=problem.urgency, description=problem.description,
                reason="No verified supporting evidence remained after excluding unverified quotes and wrong-patient pages."))
            review.append(f"Recommendation invalidated: {DESTINATION_LABELS[problem.destination]} for '{problem.description}'.")
            continue
        model_ed_supported |= problem.destination == "ed"
        problems_by_dest.setdefault(problem.destination, []).append(problem)
        _add_destination(dests, problem.destination, problem.urgency, f"{problem.description}: {problem.rationale}",
                         support, "model", problem.suggested_specialty)

    # 3. Red-flag categories relevant to each presenting problem that were never addressed (RUBRIC B6/C5).
    # Relevance comes from the problem itself (model-listed), falling back to the clinic's default list when
    # the model gave none. Follow-up added only by a red-flag rule is preceded by emergency evaluation.
    for dest, problems in problems_by_dest.items():
        relevant: list[str] = []
        for problem in problems:
            for rf_id in (problem.relevant_red_flags or RELEVANT_RED_FLAGS.get(dest, [])):
                if rf_id not in relevant:
                    relevant.append(rf_id)
        for rf_id in relevant:
            if effective_state.get(rf_id) == "not_documented":
                review.append(f"{rf_id} ({RED_FLAG_RULES[rf_id].name}) is not documented for a "
                              f"{DESTINATION_LABELS[dest]} problem; missing information is not a negative finding.")

    # 4. Tripwire discrepancies (keyword hits never establish presence)
    for hit in tripwire:
        review.append(f"Tripwire p.{hit.page}: {hit.reason}.")

    # 5. Fact-level evidence problems
    used_ids = {fid for d in dests.values() for fid in d.fact_ids}
    for vf in facts:
        f = vf.fact
        if not f.critical or vf.identity == "mismatch":
            continue
        if vf.verification in ("unverified", "ambiguous"):
            review.append(f"Critical fact {f.id} has an {vf.verification} citation: '{f.statement}'.")
        if vf.interpretation_conflict:
            review.append(f"Fact {f.id} is marked present but its quote contains a negation: '{f.quote}'.")
        if vf.usable and vf.identity == "unverified" and f.id in used_ids:
            review.append(f"Critical fact {f.id} comes from page {vf.verified_page}, which has no patient identifiers.")
        if vf.verification == "reassigned":
            flags.append(f"Citation for {f.id} corrected from p.{f.page} to p.{vf.verified_page}.")

    # 6. Completeness, reported separately from urgency (RUBRIC C6)
    incomplete: list[str] = []
    if packet.unreadable_pages:
        incomplete.append(f"Unreadable page(s) with no text layer: {packet.unreadable_pages} (OCR not supported).")
    if packet.missing_pages:
        incomplete.append(f"Fax states {packet.declared_page_count} pages but the PDF has {len(packet.pages)}.")
    if not patient_confirmed:
        incomplete.append("Packet patient could not be confirmed (name and DOB not found together on two pages).")
    if not dests:
        incomplete.append("No destination is supported by verified evidence.")
    status = "incomplete" if incomplete else "complete"

    # 7. Overall urgency and next step
    has_emergent = any(e.decision == "emergent" for e in emergencies) or dests.get("ed") is not None
    verified_emergent = model_ed_supported or any(e.decision == "emergent" and e.verified for e in emergencies)
    if has_emergent:
        overall = "emergent"  # an emergency is never hidden by incompleteness
    elif status != "complete":
        overall = "undetermined"
    else:
        overall = max((d.urgency for d in dests.values()), key=URGENCY_RANK.__getitem__)
        if extraction.referrer_urgency == "urgent" and overall == "routine":
            overall = "urgent"
            review.append("Referrer marked urgent; urgency raised from routine (referrer urgency can raise, never lower).")

    ordered = sorted(dests.values(), key=lambda d: -URGENCY_RANK[d.urgency])
    if verified_emergent:
        next_step = "Send to ED now: contact the patient and referring provider immediately."
    elif has_emergent:
        next_step = "Immediate clinician review: possible emergency with unverified evidence."
    elif review:
        next_step = "Clinician review before scheduling."
    elif status != "complete":
        next_step = "Hold: request missing information. " + " ".join(incomplete)
    elif all(d.destination == "referrer" for d in ordered):
        specialty = ordered[0].suggested_specialty or "an appropriate specialty"
        next_step = f"Return to referring provider with recommendation: refer to {specialty}."
    else:
        next_step = "Schedule: " + ", ".join(f"{DESTINATION_LABELS[d.destination]} ({d.urgency})" for d in ordered)

    return TriageResult(
        packet_name=packet.name, assessment_status=status, incomplete_reasons=incomplete, overall_urgency=overall,
        next_step=next_step, action_plan=action_plan(ordered), patient_name=extraction.patient_name, patient_dob=extraction.patient_dob,
        patient_confirmed=patient_confirmed, reference_date=reference.isoformat() if reference else None,
        referrer_urgency=extraction.referrer_urgency, referral_reason=extraction.referral_reason,
        destinations=ordered, invalidated=invalidated, emergencies=emergencies,
        review_reasons=list(dict.fromkeys(review)), flags=list(dict.fromkeys(flags)), facts=facts,
        page_identity=identity, unreadable_pages=packet.unreadable_pages, tripwire_hits=tripwire,
        red_flags=extraction.red_flags,
    )
