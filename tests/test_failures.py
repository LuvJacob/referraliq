"""Failure handling: API errors, invalid model output and unreadable PDFs must never
produce a routine recommendation (no real API calls; the client is faked)."""

import pymupdf
import pytest

from pipeline import run_triage


class FakeClient:
    """Mimics client.models.generate_content; returns or raises whatever it is given."""

    def __init__(self, outcome):
        self.calls = 0
        outcome_ref = outcome

        class Models:
            def generate_content(inner_self, **kwargs):
                self.calls += 1
                if isinstance(outcome_ref, Exception):
                    raise outcome_ref
                return type("Response", (), {"text": outcome_ref})()

        self.models = Models()


def _pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


READABLE = _pdf(["PATIENT: Jane Doe DOB: 1980-01-01. Referral for chronic knee pain, please evaluate."] * 2)


@pytest.mark.parametrize("outcome", [RuntimeError("503 service unavailable"), "{not valid json", '{"facts": "wrong type"}'])
def test_api_or_schema_failure_is_failed_and_undetermined(outcome):
    client = FakeClient(outcome)
    r = run_triage(READABLE, "x.pdf", client=client, use_cache=False)
    assert r.assessment_status == "failed"
    assert r.overall_urgency == "undetermined"
    assert "Manual triage" in r.next_step
    assert client.calls == 2  # one retry


def test_pdf_with_no_text_layer_fails_without_calling_model():
    client = FakeClient(RuntimeError("should not be called"))
    r = run_triage(_pdf(["", ""]), "scan.pdf", client=client, use_cache=False)
    assert r.assessment_status == "failed" and r.unreadable_pages == [1, 2]
    assert client.calls == 0


def test_corrupt_file_fails_cleanly():
    r = run_triage(b"this is not a pdf", "bad.pdf", client=FakeClient("{}"), use_cache=False)
    assert r.assessment_status == "failed" and r.overall_urgency == "undetermined"
