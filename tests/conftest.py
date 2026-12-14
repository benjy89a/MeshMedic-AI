"""Test-wide settings.

Tests must never reach a real LLM provider: with a key in .env, the default client would send
billed requests (and 429s would silently change behaviour). Force the deterministic policy.
Tests that exercise a provider client construct it directly with a mocked transport.
"""

import pytest

from app import config


@pytest.fixture(autouse=True)
def _force_deterministic_llm(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "deterministic")
