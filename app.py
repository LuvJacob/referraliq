"""Streamlit UI for the referral triage prototype.  Run:  streamlit run app.py"""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from pipeline import run_triage
from pipeline.models import DESTINATION_LABELS, TriageResult
from pipeline.pdf_reader import read_pdf
from pipeline.rules import RED_FLAG_RULES

load_dotenv()
PACKET_DIR = Path(__file__).parent / "packets"
URGENCY_ICON = {"emergent": "🔴 EMERGENT", "urgent": "🟠 URGENT", "routine": "🟢 ROUTINE",
                "undetermined": "⚪ UNDETERMINED: manual triage required"}

st.set_page_config(page_title="Referral Triage Prototype", layout="wide")
st.warning("**Prototype on synthetic data only.** Not approved for real patient data or clinical use. "
           "All outputs require review by qualified clinical staff.")

if "results" not in st.session_state:
    st.session_state.results = {}  # packet name -> (TriageResult, pdf bytes)


def run(name: str, data: bytes, use_cache: bool) -> None:
    with st.spinner(f"Triaging {name}..."):
        st.session_state.results[name] = (run_triage(data, name, use_cache=use_cache), data)


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Packets")
    use_cache = st.checkbox("Reuse cached model output", value=True,
                            help="Model extraction is cached by file hash. Verification and rules always re-run.")
    samples = sorted(PACKET_DIR.glob("*.pdf"))
    choice = st.selectbox("Packet folder", [p.name for p in samples]) if samples else None
    if choice and st.button("Run selected packet", type="primary"):
        run(choice, (PACKET_DIR / choice).read_bytes(), use_cache)
    if samples and st.button("Run all packets in folder"):
        for p in samples:
            run(p.name, p.read_bytes(), use_cache)
    upload = st.file_uploader("Or upload a new packet (PDF)", type="pdf")
    if upload and st.button("Run uploaded packet"):
        run(upload.name, upload.getvalue(), use_cache)

results: dict[str, tuple[TriageResult, bytes]] = st.session_state.results
if not results:
    st.title("Referral Triage")
    st.info("Choose a packet in the sidebar and run it.")
    st.stop()

# ---------------------------------------------------------------- overview
st.title("Referral Triage")
st.subheader("Overview")
st.dataframe([{
    "Packet": r.packet_name, "Patient": r.patient_name or "?", "Urgency": URGENCY_ICON[r.overall_urgency],
    "Destinations": ", ".join(DESTINATION_LABELS[d.destination] for d in r.destinations) or "-",
    "Status": r.assessment_status, "Review items": len(r.review_reasons), "Referrer said": r.referrer_urgency,
} for r, _ in results.values()], width="stretch", hide_index=True)

name = st.selectbox("Inspect packet", list(results))
result, pdf_bytes = results[name]
fact_page = {vf.fact.id: vf.verified_page or vf.fact.page for vf in result.facts}


def cite(ids: list[str]) -> str:
    return ", ".join(f"{i} (p.{fact_page.get(i, '?')})" for i in ids)


# ---------------------------------------------------------------- decision
st.divider()
st.header(f"{result.patient_name or 'Unknown patient'}  ·  DOB {result.patient_dob or '?'}"
          + ("" if result.patient_confirmed else "  ·  ⚠ identity not confirmed"))
st.caption(f"Packet: {result.packet_name}  ·  Packet reference date: {result.reference_date or 'unknown'}  ·  "
           f"Referral reason: {result.referral_reason or 'not stated'}")

c1, c2, c3 = st.columns(3)
c1.metric("Clinical urgency", URGENCY_ICON[result.overall_urgency])
c2.metric("Assessment", result.assessment_status.upper())
c3.metric("Referrer marked", result.referrer_urgency)

box = st.error if result.overall_urgency == "emergent" else st.warning if result.review_reasons or \
    result.assessment_status != "complete" else st.success
box(f"**Next step:** {result.next_step}")

if result.error:
    st.error(f"Error: {result.error}")
for reason in result.incomplete_reasons:
    st.warning(f"Assessment incomplete: {reason}")

st.subheader("Destinations")
if result.destinations:
    st.dataframe([{
        "Destination": DESTINATION_LABELS[d.destination]
                       + (f" → {d.suggested_specialty}" if d.suggested_specialty else ""),
        "Urgency": d.urgency, "Decided by": "safety rule" if d.source == "rule" else "model (verified)",
        "Why": " | ".join(d.rationale), "Evidence": cite(d.fact_ids),
    } for d in result.destinations], width="stretch", hide_index=True)
else:
    st.write("No destination supported by verified evidence.")
for inv in result.invalidated:
    st.markdown(f"~~{DESTINATION_LABELS[inv.destination]} ({inv.urgency}): {inv.description}~~ "
                f"Invalidated: {inv.reason}")

st.subheader(f"Clinician review ({len(result.review_reasons)})")
for reason in result.review_reasons:
    st.markdown(f"- {reason}")
if not result.review_reasons:
    st.write("No review triggers.")

# ---------------------------------------------------------------- evidence tabs
tab_ev, tab_rf, tab_flags, tab_pages = st.tabs(["Evidence", "Red-flag checklist", "Flags", "Pages"])

with tab_ev:
    view = st.radio("Show", ["Current and recent", "Historical", "All"], horizontal=True)
    rows = []
    for vf in result.facts:
        f = vf.fact
        if view == "Current and recent" and f.temporality == "historical":
            continue
        if view == "Historical" and f.temporality != "historical":
            continue
        rows.append({
            "Id": f.id, "Page": vf.verified_page or f.page, "Statement": f.statement, "Assertion": f.assertion,
            "When": f.temporality, "Status": f.status, "Date": f.event_date or f.date_text or "",
            "Citation": vf.verification + (" ⚠ negation" if vf.interpretation_conflict else ""),
            "Page identity": vf.identity, "Quote": f.quote, "Context from PDF": vf.context,
        })
    st.dataframe(rows, width="stretch", hide_index=True)

with tab_rf:
    assessed = {rf.rf_id: rf for rf in result.red_flags}
    findings = {e.rf_id: e for e in result.emergencies}
    st.dataframe([{
        "Id": rf_id, "Category": rule.name,
        "State": assessed[rf_id].state if rf_id in assessed else "not assessed",
        "Onset": assessed[rf_id].onset_date if rf_id in assessed else "",
        "Ongoing": assessed[rf_id].ongoing if rf_id in assessed else "",
        "Evidence": cite(assessed[rf_id].fact_ids) if rf_id in assessed else "",
        "Rule outcome": findings[rf_id].explanation if rf_id in findings else "",
    } for rf_id, rule in RED_FLAG_RULES.items()], width="stretch", hide_index=True)
    st.caption("Time windows are prototype heuristics, not validated clinical thresholds.")
    for hit in result.tripwire_hits:
        st.markdown(f"- **Tripwire {hit.rf_id}, p.{hit.page}:** {hit.reason}. _\"{hit.sentence}\"_")

with tab_flags:
    for flag in result.flags:
        st.markdown(f"- {flag}")
    if not result.flags:
        st.write("No flags.")

with tab_pages:
    st.dataframe([{"Page": p, "Identity": s, "Readable": p not in result.unreadable_pages}
                  for p, s in result.page_identity.items()], hide_index=True)
    try:
        packet = read_pdf(pdf_bytes, name)
        number = st.number_input("View page text", min_value=1, max_value=len(packet.pages), value=1)
        st.text(packet.pages[number - 1].text)
    except ValueError as exc:
        st.error(str(exc))
