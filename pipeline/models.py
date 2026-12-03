"""Data contracts for the triage pipeline.

Two groups of models live here:

1. LLM output models (LLMExtraction and its parts). Gemini is constrained to this
   JSON schema, and we re-validate its response with Pydantic. Closed vocabularies
   (Literal types) stop the model from inventing categories or urgency levels.

2. Code output models (TriageResult and its parts). Only deterministic Python code
   fills these. The LLM never decides verification status, page identity,
   assessment completeness, or the final urgency floor.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Shared vocabularies
# ---------------------------------------------------------------------------

Destination = Literal["blue", "red", "green", "ed", "referrer"]
Urgency = Literal["emergent", "urgent", "routine"]
RedFlagId = Literal["RF1", "RF2", "RF3", "RF4", "RF5", "RF6", "RF7", "RF8", "RF9"]

DESTINATION_LABELS = {
    "blue": "Blue Clinic (Cardiology)",
    "red": "Red Clinic (Orthopedics)",
    "green": "Green Clinic (Neurology)",
    "ed": "Emergency department",
    "referrer": "Back to referring provider",
}

URGENCY_RANK = {"routine": 0, "urgent": 1, "emergent": 2}


# ---------------------------------------------------------------------------
# 1. What the LLM must return
# ---------------------------------------------------------------------------


class PageIdentity(BaseModel):
    page: int = Field(description="1-based PDF page number")
    patient_name_on_page: Optional[str] = Field(
        default=None, description="Patient name printed on this page, exactly as written, or null if none"
    )
    dob_on_page: Optional[str] = Field(default=None, description="Patient DOB printed on this page as YYYY-MM-DD, or null")
    document_type: str = Field(description="e.g. fax cover, referral letter, visit note, lab, ECG, imaging, phone note")


class Fact(BaseModel):
    id: str = Field(description="Short unique id such as F1, F2")
    category: Literal[
        "referral_reason", "symptom", "red_flag", "vital_or_exam", "diagnostic",
        "history_risk", "medication", "allergy_or_reaction", "other_problem", "data_quality",
    ]
    statement: str = Field(description="One-sentence plain-English statement of the fact")
    page: int = Field(description="1-based PDF page where the quote appears")
    quote: str = Field(description="Short verbatim quote copied EXACTLY from that page (one sentence or less)")
    assertion: Literal["present", "absent", "uncertain"]
    temporality: Literal["current", "recent", "historical"]
    status: Literal["ongoing", "resolved", "unknown"]
    event_date: Optional[str] = Field(
        default=None,
        description="Date at the precision documented: YYYY-MM-DD, YYYY-MM or YYYY. Never invent a month or day. Null if unknown",
    )
    date_text: Optional[str] = Field(default=None, description="Original date wording, e.g. 'last Friday'")
    source_type: Literal[
        "clinician_note", "nurse_or_phone_note", "patient_reported", "lab", "imaging", "ecg", "list", "letter", "other"
    ]
    critical: bool = Field(description="True if this fact could change destination or urgency")


class RedFlagAssessment(BaseModel):
    rf_id: RedFlagId
    state: Literal["present", "absent", "not_documented", "uncertain"]
    fact_ids: list[str] = Field(default_factory=list, description="Ids of facts supporting this state")
    onset_date: Optional[str] = Field(
        default=None, description="Most recent episode at the precision documented (YYYY-MM-DD, YYYY-MM or YYYY), or null"
    )
    ongoing: Literal["yes", "no", "unknown"] = "unknown"
    note: str = ""


class Problem(BaseModel):
    description: str
    destination: Destination
    urgency: Urgency
    rationale: str
    fact_ids: list[str] = Field(default_factory=list)
    suggested_specialty: Optional[str] = Field(default=None, description="Only for destination 'referrer'")
    relevant_red_flags: list[RedFlagId] = Field(
        default_factory=list,
        description="Red-flag categories that must be addressed before THIS presenting problem can be scheduled safely, "
                    "judged from the clinical problem itself, not from the destination clinic",
    )


class LLMFlag(BaseModel):
    type: Literal["missing", "conflict", "outdated", "wrong_patient", "admin", "other"]
    detail: str
    pages: list[int] = Field(default_factory=list)


class LLMExtraction(BaseModel):
    patient_name: Optional[str] = None
    patient_dob: Optional[str] = Field(default=None, description="YYYY-MM-DD")
    reference_date: Optional[str] = Field(default=None, description="Fax/packet date YYYY-MM-DD")
    referrer_urgency: Literal["routine", "urgent", "emergent", "not_stated"] = "not_stated"
    referral_reason: Optional[str] = None
    pages: list[PageIdentity] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    red_flags: list[RedFlagAssessment] = Field(default_factory=list)
    problems: list[Problem] = Field(default_factory=list)
    flags: list[LLMFlag] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 2. What the code produces
# ---------------------------------------------------------------------------

IdentityStatus = Literal["match", "mismatch", "unverified"]
VerificationStatus = Literal["verified", "reassigned", "ambiguous", "unverified"]


class VerifiedFact(BaseModel):
    fact: Fact
    verification: VerificationStatus
    verified_page: Optional[int] = None  # page where the quote was actually found
    context: str = ""  # surrounding text taken from the PDF, not from the model
    identity: IdentityStatus = "unverified"
    interpretation_conflict: bool = False

    @property
    def usable(self) -> bool:
        """Only usable facts may drive a decision (RUBRIC C7)."""
        return self.verification in ("verified", "reassigned") and self.identity != "mismatch"


class TripwireHit(BaseModel):
    rf_id: str
    page: int
    term: str
    sentence: str
    reason: str


class DestinationDecision(BaseModel):
    destination: Destination
    urgency: Urgency
    rationale: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)
    source: str = "model"  # "model" or "rule"
    # "emergency" = the ED itself; "follow_up" = specialty care after an emergency finding;
    # "independent" = a separate referral for its own problem.
    relation: Literal["emergency", "follow_up", "independent"] = "independent"
    suggested_specialty: Optional[str] = None


class InvalidatedRecommendation(BaseModel):
    destination: Destination
    urgency: Urgency
    description: str
    reason: str


class EmergencyFinding(BaseModel):
    rf_id: str
    name: str
    verified: bool
    decision: Literal["emergent", "urgent_review", "historical_review"]
    explanation: str
    fact_ids: list[str] = Field(default_factory=list)


class TriageResult(BaseModel):
    packet_name: str
    assessment_status: Literal["complete", "incomplete", "failed"]
    incomplete_reasons: list[str] = Field(default_factory=list)
    overall_urgency: Literal["emergent", "urgent", "routine", "undetermined"]
    next_step: str
    action_plan: list[str] = Field(default_factory=list)  # every destination, in order of precedence
    patient_name: Optional[str] = None
    patient_dob: Optional[str] = None
    patient_confirmed: bool = False
    reference_date: Optional[str] = None
    referrer_urgency: str = "not_stated"
    referral_reason: Optional[str] = None
    destinations: list[DestinationDecision] = Field(default_factory=list)
    invalidated: list[InvalidatedRecommendation] = Field(default_factory=list)
    emergencies: list[EmergencyFinding] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    facts: list[VerifiedFact] = Field(default_factory=list)
    page_identity: dict[int, IdentityStatus] = Field(default_factory=dict)
    unreadable_pages: list[int] = Field(default_factory=list)
    tripwire_hits: list[TripwireHit] = Field(default_factory=list)
    red_flags: list[RedFlagAssessment] = Field(default_factory=list)
    error: Optional[str] = None
