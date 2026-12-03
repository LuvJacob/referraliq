"""ReferralIQ: intake UI for the referral triage prototype.   Run:  streamlit run app.py

The UI only displays results. All triage logic lives in pipeline/ (extract -> verify -> decide).
Every PDF is analyzed on its own, with its own model request, so patients are never mixed.
"""

from __future__ import annotations

import html
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from pipeline import run_triage
from pipeline.models import DESTINATION_LABELS, URGENCY_RANK, TriageResult
from pipeline.pdf_reader import read_pdf
from pipeline.rules import RED_FLAG_RULES

load_dotenv()
ROOT = Path(__file__).parent
# Rubric shown read-only in the UI; headings shifted down one level to sit inside an expander.
RUBRIC_TEXT = re.sub(r"^(#{1,5}) ", r"#\1 ", (ROOT / "RUBRIC.md").read_text(encoding="utf-8"), flags=re.MULTILINE)

URGENCY_TEXT = {"emergent": "Emergent", "urgent": "Urgent", "routine": "Routine",
                "undetermined": "Undetermined"}
STATUS_TEXT = {"complete": "Complete", "incomplete": "Incomplete", "failed": "Failed"}
# Work-queue order: emergencies first, then packets a person must triage by hand
# (an undetermined packet could be hiding an emergency), then urgent, then routine.
QUEUE_ORDER = {"emergent": 0, "undetermined": 1, "urgent": 2, "routine": 3}


@dataclass
class Referral:
    """One analyzed PDF. `id` is unique, so two uploads with the same filename never collide."""
    id: str
    filename: str
    data: bytes
    result: TriageResult


def esc(value) -> str:
    """Escape anything that came from a packet or the model before putting it in HTML.
    Packet text is untrusted: without this, a PDF could inject markup into the page."""
    return html.escape(str(value)) if value not in (None, "") else ""


def badge(kind: str, text: str) -> str:
    return f'<span class="riq-badge b-{kind}">{esc(text)}</span>'


# ---------------------------------------------------------------- setup

st.set_page_config(page_title="ReferralIQ: Intelligent Referral Triage", layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown(f"<style>{(ROOT / 'assets' / 'referraliq.css').read_text(encoding='utf-8')}</style>",
            unsafe_allow_html=True)

state = st.session_state
state.setdefault("referrals", {})     # id -> Referral
state.setdefault("selected", None)    # id of the referral open in the detail panel
state.setdefault("uploader_key", 0)   # bumping this empties the file uploader

st.markdown(
    '<div class="riq-mast"><div class="riq-word">Referral<span>IQ</span></div>'
    '<div class="riq-sub">Intelligent referral triage</div>'
    '<div class="riq-notice">Prototype for synthetic data only. Not for real patient information '
    'or clinical use. Every result needs review by qualified clinical staff.</div></div>',
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------- processing

def failed_result(filename: str, message: str) -> TriageResult:
    return TriageResult(packet_name=filename, assessment_status="failed", overall_urgency="undetermined",
                        next_step="Manual triage required: automated assessment failed.",
                        error=message, incomplete_reasons=[message])


def analyze(files) -> None:
    """Analyze each uploaded PDF independently. One failure never stops the others."""
    total = len(files)
    progress = st.progress(0.0, text=f"Analyzing 0 of {total} packets")
    log = st.container()
    rows = {}
    for f in files:
        rows[f.file_id] = log.empty()
        rows[f.file_id].markdown(f'<div class="riq-proc"><span class="state wait">Waiting</span>'
                                 f'{esc(f.name)}</div>', unsafe_allow_html=True)

    for i, f in enumerate(files, start=1):
        row = rows[f.file_id]
        row.markdown(f'<div class="riq-proc"><span class="state wait">Analyzing</span>{esc(f.name)}</div>',
                     unsafe_allow_html=True)
        data = f.getvalue()
        try:
            result = run_triage(data, f.name)  # fresh model request; cache reuse is off by default
        except Exception as exc:  # run_triage should never raise; this is a last line of defence
            result = failed_result(f.name, f"Unexpected error: {exc}")
        ref = Referral(id=uuid.uuid4().hex[:10], filename=f.name, data=data, result=result)
        state.referrals[ref.id] = ref
        ok = result.assessment_status != "failed"
        label = (f"{URGENCY_TEXT[result.overall_urgency]}, {STATUS_TEXT[result.assessment_status].lower()}"
                 if ok else "Failed")
        row.markdown(f'<div class="riq-proc"><span class="state {"ok" if ok else "bad"}">{esc(label)}</span>'
                     f'{esc(f.name)}{"" if ok else ": " + esc(result.error)}</div>', unsafe_allow_html=True)
        progress.progress(i / total, text=f"Analyzed {i} of {total} packets")

    state.selected = queue()[0].id if state.referrals else None
    state.uploader_key += 1


def upload_panel(button_label: str) -> None:
    files = st.file_uploader("Drag and drop referral packets (PDF) here, or choose Upload", type="pdf", accept_multiple_files=True,
                             key=f"uploader_{state.uploader_key}",
                             help="Drag and drop one or more faxed referral PDFs. Each is analyzed separately.")
    if files:
        st.caption(f"{len(files)} document{'s' if len(files) != 1 else ''} ready: "
                   + ", ".join(f.name for f in files))
    if st.button(button_label, type="primary", disabled=not files):
        analyze(files)
        st.rerun()


def queue() -> list[Referral]:
    return sorted(state.referrals.values(), key=lambda r: (
        QUEUE_ORDER[r.result.overall_urgency], -len(r.result.review_reasons), r.filename))


# ---------------------------------------------------------------- upload screen

def upload_screen() -> None:
    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown('<p class="riq-lede">Upload faxed referral packets. ReferralIQ reads each one, recommends '
                    'where it should go and how soon, and shows the page each finding came from.</p>',
                    unsafe_allow_html=True)
        upload_panel("Analyze Referral Packets")
    with right:
        st.markdown("#### What you get for each packet")
        st.markdown(
            '<ul class="riq-steps">'
            "<li>Destination: Cardiology, Orthopedics, Neurology, the emergency department, "
            "or back to the referring provider</li>"
            "<li>Urgency and a next step, with completeness reported separately</li>"
            "<li>Quotes checked against the PDF, with page numbers</li>"
            "<li>Missing, conflicting and outdated information, and pages that belong to another patient</li>"
            "</ul>", unsafe_allow_html=True)
        with st.expander("Read the triage rubric"):
            st.markdown(RUBRIC_TEXT)


# ---------------------------------------------------------------- dashboard

def census(refs: list[Referral]) -> None:
    count = lambda u: sum(r.result.overall_urgency == u for r in refs)  # noqa: E731
    incomplete = sum(r.result.assessment_status != "complete" for r in refs)
    cells = [("", len(refs), "Processed"), ("c-emergent", count("emergent"), "Emergent"),
             ("c-urgent", count("urgent"), "Urgent"), ("c-routine", count("routine"), "Routine"),
             ("c-undetermined", incomplete, "Incomplete or failed")]
    st.markdown('<div class="riq-census">' + "".join(
        f'<div class="{cls}"><b>{n}</b><small>{label}</small></div>' for cls, n, label in cells) + "</div>",
        unsafe_allow_html=True)
    st.caption("Clinical urgency and assessment completeness are counted independently, so one referral can "
               "appear in both (for example, an emergent referral with a missing page). Undetermined referrals "
               "are counted only under incomplete or failed.")


def queue_item(ref: Referral) -> None:
    r = ref.result
    dests = ", ".join(DESTINATION_LABELS[d.destination].split(" (")[0] for d in r.destinations) or "No destination"
    selected = " selected" if ref.id == state.selected else ""
    tag, button = st.columns([0.76, 0.24], vertical_alignment="center")
    tag.markdown(
        f'<div class="riq-tag u-{r.overall_urgency}{selected}"><div class="line">'
        f'<span class="who">{esc(r.patient_name) or "Patient not identified"}</span>'
        f'{badge(r.overall_urgency, URGENCY_TEXT[r.overall_urgency])}</div>'
        f'<div class="meta">{esc(dests)}</div>'
        f'<div class="meta">{esc(ref.filename)}'
        f'{", " + STATUS_TEXT[r.assessment_status].lower() if r.assessment_status != "complete" else ""}'
        f'{f", {len(r.review_reasons)} for review" if r.review_reasons else ""}</div></div>',
        unsafe_allow_html=True)
    if button.button("Viewing" if selected else "Open", key=f"open_{ref.id}", disabled=bool(selected),
                     width="stretch"):
        state.selected = ref.id
        st.rerun()


def dashboard() -> None:
    refs = queue()
    census(refs)
    if state.selected not in state.referrals:
        state.selected = refs[0].id

    left, right = st.columns([0.36, 0.64], gap="large")
    with left:
        st.markdown("#### Work queue")
        st.caption("Ordered by clinical priority: emergent, manual triage needed, urgent, routine.")
        for ref in refs:
            queue_item(ref)
        st.write("")
        with st.expander("Add more packets"):
            upload_panel("Analyze Referral Packets")
        if st.button("Clear session and start over", width="stretch"):
            state.referrals, state.selected = {}, None
            state.uploader_key += 1
            st.rerun()
        with st.expander("Read the triage rubric"):
            st.markdown(RUBRIC_TEXT)
    with right:
        detail(state.referrals[state.selected])


# ---------------------------------------------------------------- referral detail

def detail(ref: Referral) -> None:
    r = ref.result
    fact_page = {vf.fact.id: vf.verified_page or vf.fact.page for vf in r.facts}

    def pages_for(ids: list[str]) -> str:
        pages = sorted({fact_page[i] for i in ids if fact_page.get(i)})
        return ("p. " + ", ".join(map(str, pages))) if pages else "no verified page"

    identity = "identity confirmed on 2+ pages" if r.patient_confirmed else "identity not confirmed"
    st.markdown(
        f'<div class="riq-patient">{esc(r.patient_name) or "Patient not identified"}</div>'
        f'<div class="riq-facts"><span>DOB <b>{esc(r.patient_dob) or "unknown"}</b> ({identity})</span>'
        f'<span>Packet date <b>{esc(r.reference_date) or "unknown"}</b></span>'
        f'<span>File <b>{esc(ref.filename)}</b></span></div>'
        f'<div class="riq-facts"><span>Referral reason <b>{esc(r.referral_reason) or "not stated"}</b></span></div>',
        unsafe_allow_html=True)

    needs_review = bool(r.review_reasons) or r.assessment_status != "complete"
    st.markdown(
        '<div class="riq-decision">'
        f'<div><small>Clinical urgency</small>{badge(r.overall_urgency, URGENCY_TEXT[r.overall_urgency])}</div>'
        f'<div><small>Assessment</small>{badge(r.assessment_status, STATUS_TEXT[r.assessment_status])}</div>'
        f'<div><small>Additional clinician review</small>{"Required" if needs_review else "Not triggered"}</div>'
        f'<div><small>Referrer marked</small>{esc(r.referrer_urgency).capitalize() or "Not stated"}</div>'
        '</div>', unsafe_allow_html=True)

    tone = "n-emergent" if r.overall_urgency == "emergent" else "n-review" if needs_review else "n-routine"
    # The action plan lists every destination, so secondary referrals and return-to-referrer
    # recommendations stay visible next to the primary action.
    # "Schedule: ..." and "Return to referring provider ..." already name every destination.
    already_listed = r.next_step.startswith(("Schedule:", "Return to referring provider"))
    plan = ("<ul class='riq-plan'>" + "".join(f"<li>{esc(x)}</li>" for x in r.action_plan) + "</ul>"
            if r.action_plan and not already_listed else "")
    st.markdown(f'<div class="riq-next {tone}"><b>Next step</b>{esc(r.next_step)}{plan}</div>',
                unsafe_allow_html=True)

    routing(r, pages_for)

    if r.review_reasons:
        st.markdown('<div class="riq-review"><h4>Why additional clinician review is required</h4><ul>'
                    + "".join(f"<li>{esc(x)}</li>" for x in r.review_reasons) + "</ul></div>",
                    unsafe_allow_html=True)

    excluded = [p for p, s in r.page_identity.items() if s == "mismatch"]
    tabs = st.tabs(["Evidence", "Red-flag checklist",
                    f"Missing and conflicting ({len(r.flags) + len(r.incomplete_reasons)})",
                    f"Pages{f' ({len(excluded)} excluded)' if excluded else ''}"])
    with tabs[0]:
        evidence_tab(r)
    with tabs[1]:
        red_flag_tab(r, pages_for)
    with tabs[2]:
        issues_tab(r)
    with tabs[3]:
        pages_tab(ref, excluded)


def routing(r: TriageResult, pages_for) -> None:
    """Emergency evaluation first, then follow-up linked to the emergency, then separate referrals."""
    order = {"emergency": 0, "follow_up": 1, "independent": 2}
    dests = sorted(r.destinations, key=lambda d: (order[d.relation], -URGENCY_RANK[d.urgency]))
    ed = [d for d in dests if d.destination == "ed"]
    rest = [d for d in dests if d.destination != "ed"]
    rows: list[tuple[str, str]] = []

    def describe(d, struck: bool = False) -> str:
        name = DESTINATION_LABELS[d.destination]
        if d.destination == "referrer" and d.suggested_specialty:
            name += f": recommend {d.suggested_specialty}"
        who = "safety rule" if d.source == "rule" else "verified model recommendation"
        why = " ".join(x.strip() for x in d.rationale)
        return (f'<div class="dest">{esc(name)} {badge(d.urgency, URGENCY_TEXT[d.urgency])}</div>'
                f'<div class="why">{esc(why)} ({who}, evidence {pages_for(d.fact_ids)})</div>')

    if ed:
        rows.append(("Now", describe(ed[0])))
        rows += [("After ED evaluation" if d.relation == "follow_up"
                  else "Return" if d.destination == "referrer" else "Separate referral", describe(d)) for d in rest]
    elif rest:
        rows += [("Refer to" if d.destination != "referrer" else "Return", describe(d)) for d in rest]
    else:
        rows.append(("Routing", '<div class="dest">No destination is supported by verified evidence.</div>'
                                '<div class="why">Manual triage required.</div>'))
    for inv in r.invalidated:
        rows.append(("Not supported", f'<div class="struck">{esc(DESTINATION_LABELS[inv.destination])} '
                                      f'({esc(inv.urgency)}): {esc(inv.description)}</div>'
                                      f'<div class="why">{esc(inv.reason)}</div>'))
    st.markdown('<div class="riq-route">' + "".join(
        f'<div class="step">{esc(step)}</div><div>{body}</div>' for step, body in rows) + "</div>",
        unsafe_allow_html=True)


def evidence_tab(r: TriageResult) -> None:
    view = st.radio("Show findings", ["Current and recent", "Historical", "All"], horizontal=True,
                    label_visibility="collapsed")
    shown = [vf for vf in r.facts
             if view == "All" or (view == "Historical") == (vf.fact.temporality == "historical")]
    if not shown:
        st.caption("No findings in this view.")
        return
    st.dataframe([{
        "Page": vf.verified_page or vf.fact.page, "Finding": vf.fact.statement, "Assertion": vf.fact.assertion,
        "When": vf.fact.temporality, "Date": vf.fact.event_date or vf.fact.date_text or "",
        "Quote check": vf.verification + (" (negation conflict)" if vf.interpretation_conflict else ""),
        "Page identity": vf.identity, "Quote": vf.fact.quote,
    } for vf in shown], width="stretch", hide_index=True)
    labels = {f"{vf.fact.id}: {vf.fact.statement[:80]}": vf for vf in shown}
    pick = st.selectbox("Source context for a finding", list(labels))
    vf = labels[pick]
    if vf.context:
        st.markdown(f"**Page {vf.verified_page}**, text around the quote as it appears in the PDF:")
        st.text(vf.context)
    else:
        st.warning(f"The quote could not be found in the PDF ({vf.verification}). "
                   "Treat this finding as unverified.")


def red_flag_tab(r: TriageResult, pages_for) -> None:
    assessed = {rf.rf_id: rf for rf in r.red_flags}
    findings = {e.rf_id: e for e in r.emergencies}
    st.dataframe([{
        "Red flag": f"{rf_id} {rule.name}",
        "State": assessed[rf_id].state.replace("_", " ") if rf_id in assessed else "not assessed",
        "Onset": (assessed[rf_id].onset_date or "") if rf_id in assessed else "",
        "Ongoing": assessed[rf_id].ongoing if rf_id in assessed else "",
        "Evidence": pages_for(assessed[rf_id].fact_ids) if rf_id in assessed and assessed[rf_id].fact_ids else "",
        "Rule outcome": findings[rf_id].explanation if rf_id in findings else "",
    } for rf_id, rule in RED_FLAG_RULES.items()], width="stretch", hide_index=True)
    st.caption("Time windows are prototype heuristics, not validated clinical thresholds. "
               "'Not documented' is never treated as absent.")
    if r.tripwire_hits:
        st.markdown("**Keyword checks that disagree with the checklist**")
        for hit in r.tripwire_hits:
            st.markdown(f"- {rf_label(hit.rf_id)}, page {hit.page}: {esc(hit.reason)}.")
            st.text(hit.sentence)


def rf_label(rf_id: str) -> str:
    return f"{rf_id} ({RED_FLAG_RULES[rf_id].name})" if rf_id in RED_FLAG_RULES else rf_id


def issues_tab(r: TriageResult) -> None:
    if r.error:
        st.error(f"Automated assessment failed: {r.error}")
    for reason in r.incomplete_reasons:
        if reason != r.error:
            st.warning(f"Assessment incomplete: {reason}")
    if r.flags:
        st.markdown("\n".join(f"- {esc(f)}" for f in r.flags))
    if not (r.flags or r.incomplete_reasons):
        st.caption("No missing, conflicting or outdated information was flagged.")


def pages_tab(ref: Referral, excluded: list[int]) -> None:
    r = ref.result
    if excluded:
        st.warning("Excluded from the decision because they appear to belong to a different patient: page "
                   + ", ".join(map(str, excluded)) + ". Possible misfiled records; check privacy handling.")
    if r.page_identity:
        st.dataframe([{"Page": p, "Patient identity": s, "Readable": p not in r.unreadable_pages}
                      for p, s in r.page_identity.items()], hide_index=True, width="stretch")
    try:
        packet = read_pdf(ref.data, ref.filename)
    except ValueError as exc:
        st.error(str(exc))
        return
    number = st.number_input("View page text", min_value=1, max_value=len(packet.pages), value=1,
                             key=f"page_{ref.id}")
    st.text(packet.pages[number - 1].text or "[No text layer on this page]")


# ---------------------------------------------------------------- page

if state.referrals:
    dashboard()
else:
    upload_screen()
