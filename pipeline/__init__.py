"""Referral triage pipeline: read -> extract (LLM) -> verify (code) -> decide (code)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .extract import PROMPT_VERSION, SCHEMA_VERSION, ExtractionError, build_system_prompt, extract, resolve_model
from .models import LLMExtraction, TriageResult
from .pdf_reader import read_pdf
from .rules import decide
from .verify import check_identity, tripwire_scan, verify_facts

CACHE_DIR = Path(__file__).resolve().parent.parent / ".cache"


def _failed(name: str, message: str, unreadable: list[int] | None = None) -> TriageResult:
    return TriageResult(
        packet_name=name, assessment_status="failed", overall_urgency="undetermined",
        next_step="Manual triage required: automated assessment failed.", error=message,
        incomplete_reasons=[message], unreadable_pages=unreadable or [],
    )


def cache_key(data: bytes, model: str) -> str:
    """Key for a cached extraction. Anything that can change the model's output is part of it:
    the PDF bytes, the full system prompt (instructions + RUBRIC.md text), the prompt and schema
    versions, the JSON schema itself, and the model id. Editing the rubric invalidates the cache."""
    h = hashlib.sha256()
    for part in (data, build_system_prompt().encode("utf-8"), PROMPT_VERSION.encode(), SCHEMA_VERSION.encode(),
                 json.dumps(LLMExtraction.model_json_schema(), sort_keys=True).encode(), model.encode()):
        h.update(hashlib.sha256(part).digest())  # hash each part so boundaries cannot collide
    return h.hexdigest()


def run_triage(data: bytes, name: str, client=None, use_cache: bool = False, model: str | None = None) -> TriageResult:
    """Triage one PDF packet. Never raises; failures come back as status 'failed'.

    One packet per call: each PDF gets its own model request, so patients are never mixed.
    use_cache defaults to False so every run is a fresh model request.
    """
    try:
        packet = read_pdf(data, name)
    except ValueError as exc:
        return _failed(name, str(exc))
    if all(not p.readable for p in packet.pages):
        return _failed(name, "No readable text in this PDF (scanned image?). OCR is not supported.", packet.unreadable_pages)

    # The cache stores only the model's raw extraction. Verification and rules always re-run.
    model = resolve_model(model)
    cache_file = CACHE_DIR / f"{cache_key(data, model)}.json"
    extraction: LLMExtraction | None = None
    if use_cache and cache_file.exists():
        try:
            extraction = LLMExtraction.model_validate_json(cache_file.read_text(encoding="utf-8"))
        except ValueError:
            extraction = None  # corrupt cache entry: ignore and call the model
    if extraction is None:
        try:
            extraction, raw = extract(packet, client=client, model=model)
        except ExtractionError as exc:
            return _failed(name, str(exc), packet.unreadable_pages)
        if use_cache:
            CACHE_DIR.mkdir(exist_ok=True)
            cache_file.write_text(raw, encoding="utf-8")

    identity, patient_confirmed = check_identity(packet, extraction)
    facts = verify_facts(packet, extraction, identity)
    hits = tripwire_scan(packet, extraction, identity)
    return decide(packet, extraction, facts, identity, patient_confirmed, hits)


def run_triage_file(path: str | Path, **kwargs) -> TriageResult:
    path = Path(path)
    return run_triage(path.read_bytes(), path.name, **kwargs)
