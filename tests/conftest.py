"""Shared fixtures: no test may touch the real data directory."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_trace(tmp_path, monkeypatch):
    # The outage replay (#59) writes from every engine that sees an outage; point it at a
    # per-test file, as test_basic does for the history and the engine state.
    from app import trace

    monkeypatch.setattr(trace, "TRACE_PATH", tmp_path / "trace.db")


@pytest.fixture(autouse=True)
def _isolated_engine_state(tmp_path, monkeypatch):
    # Every engine persists its on-battery timer, and a test that builds one without this
    # wrote the real engine-state.json (test_trace did) — which the next test's engine then
    # restored as an outage in progress. Same for the history (#37).
    from app import engine, history

    monkeypatch.setattr(engine, "STATE_PATH", tmp_path / "engine-state.json")
    monkeypatch.setattr(history, "HISTORY_PATH", tmp_path / "history.db")


@pytest.fixture(autouse=True)
def _no_release_check(monkeypatch):
    # Tests never ask GitHub, and what one of them "found" is forgotten afterwards.
    import httpx

    from app import release_check

    def refuse(request):
        raise AssertionError(f"a test tried to reach {request.url}")

    monkeypatch.setattr(release_check, "_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    for name in ("_latest", "_checked_at", "_error", "_asked"):
        monkeypatch.setattr(release_check, name, None)
