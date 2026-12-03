"""Step 3: deterministic verification of everything the model claimed.

- Patient identity per page (match / mismatch / unverified)
- Quote verification against the actual PDF text, with source-derived context
- Negation consistency check
- Keyword tripwire scan for red flags the model may have missed or contradicted

Nothing here trusts the model's interpretation. Keyword hits never establish that a
finding is present; they can only trigger clinician review.
"""

from __future__ import annotations

import re
import unicodedata

from .models import Fact, IdentityStatus, LLMExtraction, RedFlagAssessment, TripwireHit, VerifiedFact
from .pdf_reader import Packet

CONTEXT_CHARS = 200
NEGATION_CUE = re.compile(r"\b(no|not|denies|denied|without|negative for|absence of|never)\b", re.IGNORECASE)
# A quote that IS a negative statement ("No chest pain at rest", "Denies weakness").
# Negation words inside a positive statement ("hives without wheezing") are not conflicts.
NEGATED_STATEMENT = re.compile(r"^\W*(no|not|denies|denied|without|negative for|absence of|never)\b", re.IGNORECASE)
# A negated statement about missing DOCUMENTATION, not about the patient ("No subsequent assessment is
# enclosed", "No emergency assessment documented"). It needs both a record-type noun and a documentation
# verb, so clinical negatives such as "No chest pain at rest" or "No fever reported" still count as conflicts.
DOCUMENTATION_GAP = re.compile(
    r"^\W*(no|not|without)\s+(?:[\w-]+\s+){0,3}?"
    r"(assessments?|evaluations?|notes?|records?|reports?|documentation|paperwork|results?|letters?|"
    r"follow-?up|work-?up|imaging|labs?|cop(?:y|ies)|forms?)\b"
    r".*\b(enclosed|documented|attached|available|included|provided|received|on file|recorded|obtained|"
    r"completed|performed|in (?:the )?(?:packet|chart|record))\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Text normalization
# ---------------------------------------------------------------------------

_CHAR_MAP = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "−": "-", "‐": "-", "‑": "-", "­": "-",
})


def normalize(text: str) -> str:
    """Unicode-normalize and unify quote/dash characters (display-safe)."""
    return unicodedata.normalize("NFKC", text or "").translate(_CHAR_MAP)


def _compact(text: str) -> tuple[str, list[int]]:
    """Lowercase and drop whitespace and hyphens, keeping a map back to original positions.

    Matching on this compact key makes quote checks robust to line breaks, extra spaces,
    and words hyphenated across lines.
    """
    chars: list[str] = []
    positions: list[int] = []
    for i, ch in enumerate(text):
        if ch.isspace() or ch == "-":
            continue
        for lowered in ch.lower():
            chars.append(lowered)
            positions.append(i)
    return "".join(chars), positions


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def find_quote(quote: str, page_text: str) -> str | None:
    """Return a context excerpt from page_text if the quote occurs there, else None."""
    quote_key, _ = _compact(normalize(quote))
    if len(quote_key) < 4:  # too short to be meaningful evidence
        return None
    page_norm = normalize(page_text)
    page_key, positions = _compact(page_norm)
    start = page_key.find(quote_key)
    if start < 0:
        return None
    begin, end = positions[start], positions[start + len(quote_key) - 1] + 1
    excerpt = page_norm[max(0, begin - CONTEXT_CHARS):end + CONTEXT_CHARS]
    return _collapse(excerpt)


# ---------------------------------------------------------------------------
# Patient identity
# ---------------------------------------------------------------------------

_LABELLED_DOB = re.compile(
    r"(?:\bDOB\b|date of birth)[:\s]*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE
)


def normalize_dob(value: str | None) -> str | None:
    """Convert YYYY-MM-DD or MM/DD/YYYY to YYYY-MM-DD."""
    if not value:
        return None
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if m:
        month, day, year = m.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return None


def _labelled_dobs(text: str) -> set[str]:
    return {d for d in (normalize_dob(v) for v in _LABELLED_DOB.findall(text)) if d}


def _last_name(name: str | None) -> str | None:
    parts = (name or "").replace(",", " ").split()
    return parts[-1].lower() if parts else None


# An explicitly labelled patient name field at the start of a line ("PATIENT: John Smith",
# "Patient Name: Smith, John", "Name: ..."), whose value is capitalized words. Prose such as
# "spoke with patient: she reports" does not qualify. Stays on one line.
_LABELLED_NAME = re.compile(
    r"^[ \t]*(?i:patient(?:[ \t]+name)?|name)[ \t]*:[ \t]*"
    r"([A-Z][A-Za-z'.\-]*(?:[ \t,]+[A-Z][A-Za-z'.\-]*){0,3})",
    re.MULTILINE,
)
_TITLES = {"mr", "mrs", "ms", "miss", "dr", "jr", "sr", "dob", "mrn"}


def _name_tokens(name: str | None) -> set[str]:
    """Meaningful name parts: lowercase, no initials, no titles ('Dr. J. Smith' -> {'smith'})."""
    tokens = re.split(r"[\s,\-]+", (name or "").lower())
    return {t.strip(".'") for t in tokens if len(t.strip(".'")) > 1 and t.strip(".'") not in _TITLES}


def _explicit_other_name(text: str, patient_tokens: set[str]) -> bool:
    """True when the page labels a patient name that is clearly someone else.

    Conservative on purpose: the labelled name must have at least two meaningful parts
    and share NONE of them with the packet patient's name. 'Jane Smith' vs 'Jane Doe'
    (shared first name, possible name change) or a bare 'Smith' stays ambiguous.
    """
    labelled = [_name_tokens(m) for m in _LABELLED_NAME.findall(text)]
    if any(tokens & patient_tokens for tokens in labelled):
        return False  # the page also names our patient
    return any(len(tokens) >= 2 for tokens in labelled)


def check_identity(packet: Packet, extraction: LLMExtraction) -> tuple[dict[int, IdentityStatus], bool]:
    """Return (identity status per page, whether the packet patient is confirmed by code).

    The patient is confirmed when their last name and DOB both appear on at least two pages.
    A page is a mismatch when it prints a DOB that conflicts with the patient's DOB, or, with
    no DOB on the page, when it explicitly labels a clearly different patient name.
    Pages without identifiers stay "unverified" and are not excluded.
    """
    dob = normalize_dob(extraction.patient_dob)
    last = _last_name(extraction.patient_name)
    statuses: dict[int, IdentityStatus] = {p.number: "unverified" for p in packet.pages}
    if not dob or not last:
        return statuses, False

    def confirms_patient(text: str) -> bool:
        has_dob = dob in text or dob in _labelled_dobs(text)
        return has_dob and last in text.lower()

    confirmed = sum(1 for p in packet.pages if confirms_patient(p.text)) >= 2
    if not confirmed:
        return statuses, False

    full_name = (extraction.patient_name or "").lower()
    patient_tokens = _name_tokens(extraction.patient_name)
    for page in packet.pages:
        dobs = _labelled_dobs(page.text)
        other_name = _explicit_other_name(page.text, patient_tokens)
        if dobs:
            if dob not in dobs:
                statuses[page.number] = "mismatch"
            elif dobs == {dob} and not other_name:
                statuses[page.number] = "match"
            # our DOB plus another DOB, or our DOB with a different name: stays "unverified"
        elif other_name:
            statuses[page.number] = "mismatch"
        elif full_name and full_name in page.text.lower():
            statuses[page.number] = "match"
    return statuses, True


# ---------------------------------------------------------------------------
# Fact verification
# ---------------------------------------------------------------------------


_YEAR_ONLY = re.compile(r"^\D*((?:19|20)\d{2})\D*$")
_MONTH_YEAR = re.compile(
    r"^\D*?(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+((?:19|20)\d{2})"
    r"|(\d{1,2})/((?:19|20)\d{2})|((?:19|20)\d{2})-(\d{2}))\D*$",
    re.IGNORECASE,
)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def preserve_date_precision(fact: Fact) -> Fact:
    """Undo invented precision. If the original wording gives only a year (or a month and year) but the
    model returned a full date, keep only what was documented: "2024" stays "2024", never "2024-01-01"."""
    if not fact.event_date or len(fact.event_date) != 10 or not fact.date_text:
        return fact
    text = fact.date_text.strip()
    if m := _MONTH_YEAR.match(text):  # checked first: "March 2024" is a month, not just a year
        if m.group(1):
            year, month = m.group(2), _MONTHS.index(m.group(1).lower()[:3]) + 1
        elif m.group(3):
            year, month = m.group(4), int(m.group(3))
        else:
            year, month = m.group(5), int(m.group(6))
        partial = f"{year}-{int(month):02d}"
        return fact.model_copy(update={"event_date": partial}) if fact.event_date.startswith(partial) else fact
    if (m := _YEAR_ONLY.match(text)) and fact.event_date.startswith(m.group(1)):
        return fact.model_copy(update={"event_date": m.group(1)})
    return fact


def verify_facts(packet: Packet, extraction: LLMExtraction, identity: dict[int, IdentityStatus]) -> list[VerifiedFact]:
    """Check every quote against the real page text (RUBRIC C7)."""
    page_by_number = {p.number: p for p in packet.pages}
    results: list[VerifiedFact] = []

    for fact in extraction.facts:
        fact = preserve_date_precision(fact)
        cited = page_by_number.get(fact.page)
        context = find_quote(fact.quote, cited.text) if cited else None

        if context is not None:
            verification, verified_page = "verified", fact.page
        else:
            # Look for the quote on other pages, but only identity-compatible ones.
            matches = [
                (p.number, ctx)
                for p in packet.pages
                if p.number != fact.page and identity.get(p.number) != "mismatch"
                and (ctx := find_quote(fact.quote, p.text)) is not None
            ]
            if len(matches) == 1:
                verification, (verified_page, context) = "reassigned", matches[0]
            elif len(matches) > 1:
                verification, verified_page, context = "ambiguous", None, ""
            else:
                verification, verified_page, context = "unverified", None, ""

        page_for_identity = verified_page or fact.page
        results.append(VerifiedFact(
            fact=fact,
            verification=verification,
            verified_page=verified_page,
            context=context or "",
            identity=identity.get(page_for_identity, "unverified"),
            interpretation_conflict=(fact.assertion == "present" and bool(NEGATED_STATEMENT.match(fact.quote))
                                     and not DOCUMENTATION_GAP.match(fact.quote)),
        ))
    return results


# ---------------------------------------------------------------------------
# Keyword tripwire (RUBRIC C9)
# ---------------------------------------------------------------------------

TRIPWIRE_TERMS: dict[str, list[str]] = {
    "RF1": [r"chest (pain|pressure|tightness|discomfort)[^.]{0,80}\bat rest\b", r"\bat rest\b[^.]{0,80}chest",
            r"diaphore", r"\bsweat(ing|y)\b"],
    "RF2": [r"slurr", r"speech (difficulty|disturbance)", r"aphasia", r"facial droop", r"hemipar",
            r"(arm|leg|hand|face) (weakness|numbness)", r"sudden(ly)?[^.]{0,40}(weak|numb)", r"vision loss"],
    "RF3": [r"\bfaint(ed|ing)\b", r"syncop", r"passed out", r"loss of consciousness"],
    "RF4": [r"\bHR\s*(3\d|[12]\d)\b", r"heart block", r"ventricular tachycardia", r"\bBP\s*([4-8]\d)/\d+"],
    "RF5": [r"(short(ness)? of breath|dyspnea) at rest", r"SpO2\s*([5-8]\d)\s*%"],
    "RF6": [r"thunderclap", r"worst headache", r"neck stiffness", r"papilledema"],
    "RF7": [r"seizure", r"convuls", r"confus"],
    "RF8": [r"incontinen", r"saddle", r"urinary retention", r"bowel or bladder"],
    "RF9": [r"open fracture", r"compartment syndrome", r"pulseless", r"dislocat", r"septic"],
}

# Return-precaution and conditional sentences describe hypotheticals, not events.
_HYPOTHETICAL = re.compile(r"\b(call 911|if|return precautions|counsel+ed|advised)\b", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", _collapse(normalize(text))) if s]


def _is_negated(sentence: str, match_start: int) -> bool:
    return bool(NEGATION_CUE.search(sentence[max(0, match_start - 60):match_start]))


def tripwire_scan(packet: Packet, extraction: LLMExtraction, identity: dict[int, IdentityStatus]) -> list[TripwireHit]:
    """Find non-negated warning terms that disagree with the model's red-flag checklist."""
    states: dict[str, RedFlagAssessment] = {rf.rf_id: rf for rf in extraction.red_flags}
    fact_quotes = {f.id: _compact(normalize(f.quote))[0] for f in extraction.facts}
    hits: list[TripwireHit] = []
    seen: set[tuple[str, int, str]] = set()

    for page in packet.pages:
        if identity.get(page.number) == "mismatch" or not page.readable:
            continue
        for sentence in _sentences(page.text):
            if _HYPOTHETICAL.search(sentence):
                continue
            for rf_id, patterns in TRIPWIRE_TERMS.items():
                assessment = states.get(rf_id)
                state = assessment.state if assessment else "not_documented"
                if state in ("present", "uncertain"):
                    continue  # already escalated or already a review trigger
                for pattern in patterns:
                    m = re.search(pattern, sentence, re.IGNORECASE)
                    if not m or _is_negated(sentence, m.start()):
                        continue
                    if state == "absent":
                        sentence_key = _compact(sentence)[0]
                        support = [fact_quotes.get(fid, "") for fid in assessment.fact_ids]
                        if any(q and (q in sentence_key or sentence_key in q) for q in support):
                            continue  # this sentence is the cited "absent" evidence itself
                        reason = f"Model marked {rf_id} absent, but this sentence mentions '{m.group(0)}'"
                    else:
                        reason = f"Model marked {rf_id} not documented, but this sentence mentions '{m.group(0)}'"
                    key = (rf_id, page.number, m.group(0).lower())
                    if key not in seen:
                        seen.add(key)
                        hits.append(TripwireHit(rf_id=rf_id, page=page.number, term=m.group(0),
                                                sentence=sentence[:300], reason=reason))
                    break
    return hits
