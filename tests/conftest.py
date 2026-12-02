"""Shared helpers: build packets and model extractions by hand so the verify and
rules layers can be tested deterministically, with no API calls."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.models import Fact, LLMExtraction, Problem, RedFlagAssessment  # noqa: E402
from pipeline.pdf_reader import Packet, PageText  # noqa: E402
from pipeline.rules import decide  # noqa: E402
from pipeline.verify import check_identity, tripwire_scan, verify_facts  # noqa: E402

PATIENT = "Jane Doe"
DOB = "1980-01-01"
HEADER = f"PATIENT: {PATIENT}\nDOB: {DOB} MRN: 12345\n"
OTHER_HEADER = "PATIENT: John Smith\nDOB: 1950-05-05 MRN: 99999\n"


def make_packet(bodies: list[str], declared: int | None = None, headers: list[str] | None = None) -> Packet:
    headers = headers or [HEADER] * len(bodies)
    pages = [PageText(number=i + 1, text=h + b) for i, (h, b) in enumerate(zip(headers, bodies))]
    return Packet(name="test.pdf", pages=pages, declared_page_count=declared,
                  unreadable_pages=[p.number for p in pages if not p.readable])


def fact(id: str, page: int, quote: str, **kw) -> Fact:
    defaults = dict(category="symptom", statement=quote, assertion="present", temporality="current",
                    status="ongoing", event_date=None, date_text=None, source_type="clinician_note", critical=True)
    defaults.update(kw)
    return Fact(id=id, page=page, quote=quote, **defaults)


def rf(rf_id: str, state: str, fact_ids=(), onset=None, ongoing="unknown") -> RedFlagAssessment:
    return RedFlagAssessment(rf_id=rf_id, state=state, fact_ids=list(fact_ids), onset_date=onset, ongoing=ongoing)


def all_absent_except(*overrides: RedFlagAssessment, absent_fact: str = "F0") -> list[RedFlagAssessment]:
    """A full RF1-RF9 checklist marked 'absent' (supported by fact F0), with overrides."""
    by_id = {o.rf_id: o for o in overrides}
    return [by_id.get(f"RF{i}", rf(f"RF{i}", "absent", [absent_fact])) for i in range(1, 10)]


def problem(dest: str, urgency: str, fact_ids, description="problem") -> Problem:
    return Problem(description=description, destination=dest, urgency=urgency, rationale="test", fact_ids=list(fact_ids))


def extraction(**kw) -> LLMExtraction:
    defaults = dict(patient_name=PATIENT, patient_dob=DOB, reference_date="2026-11-10", referrer_urgency="routine")
    defaults.update(kw)
    return LLMExtraction(**defaults)


def triage(packet: Packet, ex: LLMExtraction):
    identity, confirmed = check_identity(packet, ex)
    facts = verify_facts(packet, ex, identity)
    hits = tripwire_scan(packet, ex, identity)
    return decide(packet, ex, facts, identity, confirmed, hits)


# The negative statement used by all_absent_except() as its supporting evidence.
NEGATIVE_BODY = "Review of systems: patient reports feeling generally well today overall."
NEGATIVE_FACT = fact("F0", 1, "patient reports feeling generally well today", assertion="absent", critical=False)
