"""Shared test setup: no tracing, and no real Supabase, web search or research API keys even when .env sets them."""

import pytest
from langsmith import tracing_context

from harcerz_zwiadowca import config


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setattr(config, "SUPABASE_DB_URL", None)
    monkeypatch.setattr(config, "HARCERZ_API_DB_URL", None)
    monkeypatch.setattr(config, "SERPER_API_KEY", None)
    monkeypatch.setattr(config, "NCBI_API_KEY", None)
    monkeypatch.setattr(config, "OPENALEX_API_KEY", None)
    with tracing_context(enabled=False):
        yield
