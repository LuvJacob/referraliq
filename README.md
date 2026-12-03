# ReferralIQ: Intelligent Referral Triage

> **Prototype on synthetic data only.** Not approved for real patient data or clinical use. Every output is a recommendation for qualified clinical staff to review. The free Gemini tier may use submitted content to improve Google's products, so never submit real patient information.

An intake triage tool for three specialty clinics: Blue (Cardiology), Red (Orthopedics) and Green (Neurology). It reads a faxed referral PDF and decides:
- where the patient should go (one or more of the three clinics, the emergency department, or back to the referring provider);
- how urgently (emergent, urgent, routine);
- what happens next.

Every fact behind a decision shows its packet page and a quote checked against the PDF.

## How to run

Requirements: Python 3.10+, internet access, and a free Gemini API key from [Google AI Studio](https://aistudio.google.com) ("Get API key"). No paid services or special hardware.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # then paste your key after GEMINI_API_KEY=
streamlit run app.py
```

On macOS/Linux, use `source .venv/bin/activate` and `cp`. The app opens at http://localhost:8501 (bound to localhost only). Drag one or more referral PDFs onto the upload area and choose **Analyze Referral Packets**. Each PDF is analyzed on its own, with its own model request, so patients are never mixed. A per-document status shows progress, and a packet that fails does not stop the others. Results go into a work queue ordered by clinical priority (emergent, manual triage needed, urgent, routine); open any referral to see its decision, routing, evidence and flags. **Clear session and start over** empties the queue.

**Test packets.** The six sample packets that came with the assignment are **not included in this repository**, because the assignment brief doesn't say they may be redistributed. To use them, take them from the assignment materials and save them as `packets/packet_01.pdf` to `packets/packet_06.pdf`. You can also upload any synthetic referral PDF of the same kind; the app needs no packet-specific setup. Never upload real patient data.

**Without a key or internet:**
- The UI still runs and shows a clear **FAILED / UNDETERMINED** result. It never gives a guessed recommendation.
- The offline test suite runs fully: `pytest -m "not live"`.
- Model output caching is **off by default**: every analysis is a fresh Gemini request. Code can opt in with `run_triage(..., use_cache=True)`. The cache key hashes the PDF bytes, the full system prompt (instructions + RUBRIC.md text), `PROMPT_VERSION`, `SCHEMA_VERSION`, the JSON schema and the model id, so editing the rubric or prompt never reuses stale output.

Live tests that call Gemini: `pytest -m live`. They always make fresh requests (`use_cache=False`). The 2 synthetic-packet tests build their PDFs in code and always run. The 6 sample-packet tests are skipped unless the sample packets are in `packets/` (see above).

**Evaluation results at submission (2026-12-02):**
- **53 offline tests passed.** These cover verification, identity, rules, failure handling and rubric consistency, with no API key needed.
- **8 live integration tests passed.** These made fresh Gemini requests on the 6 sample packets and 2 synthetic packets generated in code.
- **5 independently written synthetic referral packets were tested through the browser UI.** They were not seen during development and are not part of the automated suite.
- **5/5 agreement** with each packet author's provisional expected overall urgency and primary referral destination(s).
- **This is not clinical validation.** All expected outcomes are provisional readings by non-clinicians, and a clinician has not reviewed the rules, time windows or results. The numbers show the prototype behaves as designed on a small synthetic set, not that it is clinically safe.

## Demo video

> **PLACEHOLDER: the demo video link will be added here before submission.** (A 90-second to 2-minute walkthrough of the tool working.)

## How it works

```
PDF ─► 1. pdf_reader   per-page text (PyMuPDF), unreadable-page and missing-page checks
    ─► 2. extract      Gemini returns structured JSON: page-cited facts, RF1–RF9 red-flag checklist,
                       proposed problems/destinations, flags. RUBRIC.md is in the prompt.
    ─► 3. verify       code checks every quote against the real page text, patient identity per page,
                       negation conflicts, and a keyword "tripwire" scan for missed red flags
    ─► 4. rules        code applies the red-flag safety floor, revalidates every proposal against
                       surviving evidence, collects review triggers, reports completeness
    ─► 5. app.py       ReferralIQ Streamlit UI: multi-file upload, priority work queue, decision,
                       routing (immediate vs follow-up), evidence, red-flag checklist, flags, pages
```

| File | Role |
|---|---|
| `pipeline/pdf_reader.py` | PDF → one text string per page; declared page count from fax footer/cover |
| `pipeline/extract.py` | Prompt construction, Gemini call, schema validation, one retry |
| `pipeline/models.py` | Pydantic contracts: what the model must return vs. what code produces |
| `pipeline/verify.py` | Quote verification, citation reassignment, identity checks, tripwire |
| `pipeline/rules.py` | Deterministic decision rules (RUBRIC section C) |
| `pipeline/__init__.py` | Orchestration, failure handling, versioned cache key |
| `app.py` | ReferralIQ UI (Streamlit); `assets/referraliq.css` and `.streamlit/config.toml` hold the visual theme |
| `tests/` | Offline unit tests (fixtures, fake client) + live tests (samples + synthetic packets) |

## Technology and design decisions

| Component | Choice | Why | Considered instead |
|---|---|---|---|
| Reading PDFs | **PyMuPDF** | Fast, keeps per-page text so citations are exact; no system dependencies | pdfplumber (slower), OCR/Tesseract (skipped: samples have a text layer; image-only pages are detected and flagged instead) |
| Extracting information | **Gemini Flash** with a JSON schema | Reads clinical language, negation and context far better than keyword rules; free tier; schema-constrained output | Rules only (brittle on unseen phrasing), local Ollama (free but weaker and slower), Claude (needs a paid key) |
| Reaching a decision | **Hybrid: LLM proposes, code decides** | The model is good at reading; code is predictable and auditable. Code can add the ED or raise urgency but never lowers it, and it alone sets verification, identity and completeness | LLM-only (can hallucinate evidence; hard to defend), rules-only (fails on unseen packets) |
| Presenting results | **Streamlit** | Interactive web UI in pure Python; file upload built in | Flask + HTML (more code), React (overkill for 3 hours) |
| Checking my work | **pytest** with hand-built fixtures and a fake API client, plus live tests | Rules and verification are tested deterministically and for free; live tests cover the real model | Only eyeballing the six samples (doesn't prove generalization) |

## Rubric

[RUBRIC.md](RUBRIC.md) defines:
- what to extract, with what / why / where / missing-conflicting-outdated handling for each item;
- the scope of each destination;
- nine red-flag categories (RF1–RF9) with prototype time windows;
- the decision rules, and what we deliberately leave out.

The tool uses it in two ways:
1. The full text of RUBRIC.md is placed in the model prompt, so editing the rubric changes extraction behavior with no code change.
2. `pipeline/rules.py` implements section C with the same RF IDs and windows. A test fails if code and rubric drift apart.

## How the tool decides

1. **Red-flag checklist.** The model must give a state for all nine categories (present / absent / not documented / uncertain). "Not documented" is never treated as negative, and an "absent" claim needs its own verified quote. A category that is not documented triggers clinician review when it is relevant to the *presenting problem* (the model lists relevant categories per problem; if it lists none, the clinic's conservative default set is used). An "uncertain" category always triggers review.
2. **Safety floor.** A verified red flag within its time window adds the **Emergency department (emergent)** plus a specialty follow-up. Outside the window but unresolved → urgent with prompt clinician review. Old findings are never assumed safe. Unknown date → treated as recent.
3. **Revalidation.** Each model-proposed destination is kept only if at least one of its supporting facts survived quote verification and identity checks. Otherwise it's shown struck through as invalidated, and review is triggered.
4. **Combine.** Overall urgency is the highest destination urgency. The referrer's urgency can raise it, never lower it.
5. **Next step**, in order of precedence: Send to ED now → Immediate clinician review (unverified emergency) → Clinician review → Hold for missing information → Return to referring provider → Schedule. Below it, an **action plan** lists every destination: emergency evaluation first, then follow-up linked to the emergency finding ("After emergency evaluation"), then separate referrals and return-to-referrer recommendations, so no secondary destination is hidden.

## Evidence and uncertainty

- **Citations.** The model must give a page and a short verbatim quote. Code normalizes whitespace, hyphens and quote characters and checks the quote against that page. If it's found on exactly one other page of the same patient, the citation is corrected and flagged. Several matches → "ambiguous"; none → "unverified". The context shown next to each quote is taken from the PDF, not the model.
- **Patient identity.** Each page is *match*, *mismatch* or *unverified*. Pages printing a conflicting DOB are excluded from the decision and flagged as a privacy issue. A page with no DOB is also excluded when its labelled patient-name field names a clearly different person (at least two name parts, none shared with the patient). Ambiguous names, such as a shared first name or a single surname, are kept as *unverified* rather than excluded. Pages with no identifiers are kept but marked.
- **Timing.** The packet reference date is shown at the top. Facts are labeled current / recent / historical and ongoing / resolved. Dates keep the precision the document gives (`2024`, `2024-03` or a full date); code removes any month or day the model added to a year-only or month-only date. For red-flag timing, a partial date is read as its latest possible day (capped at the packet date), the safe-side assumption.
- **Completeness is separate from urgency.** Unreadable pages, missing pages (cover says N, PDF has fewer) or an unconfirmed patient make the assessment *incomplete*. An incomplete packet with a verified emergency still shows **EMERGENT**. Without one it shows **UNDETERMINED: manual triage required**, never routine. API errors and invalid model output after one retry give **FAILED**.
- **Negation check.** A fact marked "present" whose quote starts with a negation ("No chest pain at rest") is flagged as an interpretation conflict. Statements about missing documentation ("No subsequent assessment is enclosed") are exempt; this requires both a record-type word and a documentation verb, so clinical negatives are still checked.
- **Tripwire.** A deterministic keyword scan triggers review when warning terms appear but the model marked the category not documented, or contradicted its "absent" claim. Keyword hits never count as findings on their own.

## Handling new packets

Upload any PDF in the app; no code change is needed. Nothing in the code or prompt refers to the sample patients. Unseen packets go through the same extraction, verification and rules. Five independently written synthetic packets were also run through the UI (see the evaluation results under "How to run"). The live test suite includes two synthetic packets the system has never seen: one with only negated and historical symptoms, and one with a wrong-patient page, a missing page and an embedded prompt-injection line.

## Where I invested, and what I skipped

**Invested in:** evidence verification, patient-identity checks, red-flag safety rules, honest failure states, and a test suite that runs without an API key.

**Skipped:**
- OCR for scanned faxes (detected and flagged instead).
- Per-page or multi-pass LLM calls.
- Editing or overriding decisions in the UI.
- Exporting or sending results.
- Authentication and audit logging.
- Clinician validation of the rules and time windows.

**Known limitations** (as of the final backend, commit `3b6b962`):
- **Evidence:**
  - Code checks that each quote really appears on the cited page, not that it fully proves the finding. Whether a quote substantiates its statement depends on the prompt and on human review of the quote and the context.
  - The negation check only catches quotes that *start* with a negation word. Its exemption for statements about missing documentation is keyword-based, so unusual phrasing can be missed or wrongly flagged.
  - The keyword tripwire skips conditional and advice sentences ("if…", "call 911…", "advised…") to avoid false alarms. A real event described in such a sentence won't trigger it.
- **Dates:** the code guard that strips an invented month or day only works when the model also returns the original date wording. If the model gives a full date with no wording, only the prompt prevents invented precision.
- **Review triggers:**
  - The model chooses which red-flag categories are relevant to each problem. If it under-lists them, fewer reviews fire; the clinic's conservative defaults apply only when it lists none.
  - Some review reasons are still conservative rather than clinically essential (for example, an unrecorded heart rate for routine palpitations).
- **Urgency:** code never lowers an urgency the model proposes. If the model calls a post-ED follow-up "emergent", the follow-up shows as emergent.
- **Patient identity:**
  - The patient is confirmed only when name and DOB appear together on at least two pages.
  - DOBs are recognized in `YYYY-MM-DD` and `MM/DD/YYYY` formats only.
  - A page with no DOB is excluded only when it has a labelled patient-name field at the start of a line that clearly names someone else.
- **Model:**
  - Results vary somewhat between runs, even at temperature 0. Decisions were stable across the runs tested, but model-written wording and flags change.
  - The model id (`gemini-3.8-flash`) may be renamed or retired; set `GEMINI_MODEL` in `.env` to switch.
  - The free tier has rate limits. Each packet takes roughly 30–60 seconds, and packets are processed one at a time.
- **Scope:**
  - No OCR, so image-only pages are flagged as unreadable rather than read.
  - Red-flag time windows are prototype heuristics; "current" means 2 days.
  - Results live only in the browser session: they are lost on refresh, with no export, audit log or authentication.
  - Rules, windows and sample expectations are not clinician-validated.

## AI tools used

- **Claude Code**: requirements analysis, rubric drafting, code generation and test writing, under my direction and review.
- **Google Gemini Flash**: inside the application, for structured fact extraction.
- **OpenAI GPT**: an independent external review of the app's results on the five extra synthetic packets. Its findings informed the final reliability pass.

## What I would not trust this system to decide on its own

It shouldn't make any final disposition without a person, and especially not:
- sending someone home instead of to the ED;
- downgrading a referrer's concern;
- resolving conflicting records.

The red-flag windows are prototype heuristics, not validated thresholds. The model can still misread a page in ways a verified quote doesn't reveal, such as attributing a finding to the wrong time. A packet can also omit the one fact that matters. The tool's job is to make a clinician's review faster and to make sure the dangerous cases reach the top of the pile, not to replace that review.
