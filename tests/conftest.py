"""Shared fixtures: no test may touch the real data directory."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_trace(tmp_path, monkeypatch):
    # The outage replay (#59) writes from every engine that sees an outage; point it at a
    # per-test file, as test_basic does for the history and the engine state.
    from app import trace

    monkeypatch.setattr(trace, "TRACE_PATH", tmp_path / "trace.db")
