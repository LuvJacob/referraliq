"""Cache key covers everything that can change the model output (no API)."""

from conftest import HEADER

import pipeline
from pipeline import cache_key


def test_cache_key_changes_with_pdf_model_rubric_and_prompt_version(monkeypatch):
    base = cache_key(b"pdf", "model-a")
    assert cache_key(b"pdf", "model-a") == base
    assert cache_key(b"other", "model-a") != base
    assert cache_key(b"pdf", "model-b") != base
    monkeypatch.setattr(pipeline, "build_system_prompt", lambda: HEADER + "edited rubric")
    assert cache_key(b"pdf", "model-a") != base
    monkeypatch.undo()
    monkeypatch.setattr(pipeline, "PROMPT_VERSION", "999")
    assert cache_key(b"pdf", "model-a") != base


def test_run_triage_does_not_use_cache_by_default():
    import inspect
    assert inspect.signature(pipeline.run_triage).parameters["use_cache"].default is False
