"""Looking for a new release (app/release_check.py): opt-in, harmless, and never wrong.

The rule that matters most is the first one tested: without the switch or the button no
request leaves the appliance.
"""

import asyncio
import inspect

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, release_check
from app.config import AppConfig, load_config, save_config
from app.engine import Engine

real_client = release_check._client  # before the autouse fixture replaces it
TAG = release_check.RELEASES_URL + "/tag/"


@pytest.fixture
def github(monkeypatch):
    """A stand-in for GitHub: ``github.answer`` is a Location, a response or an exception."""

    class GitHub:
        answer: object = TAG + "v4.9.0"
        requests: list = []

        async def handle(self, request):
            self.requests.append(request)
            a = self.answer
            if callable(a):
                a = await a()
            if isinstance(a, Exception):
                raise a
            return a if isinstance(a, httpx.Response) else httpx.Response(302, headers={"location": a})

    gh = GitHub()
    gh.requests = []

    def client():
        c = real_client()
        return httpx.AsyncClient(transport=httpx.MockTransport(gh.handle), headers=c.headers,
                                 follow_redirects=c.follow_redirects)

    monkeypatch.setattr(release_check, "_client", client)
    monkeypatch.setattr(release_check, "__version__", "4.8.0")
    return gh


async def _spin(monkeypatch, wanted, ticks):
    """Run the daily task for ``ticks`` rounds without waiting for them."""
    done = asyncio.Event()
    left = [ticks]
    sleep = asyncio.sleep

    async def fast(_):
        left[0] -= 1
        if left[0] < 0:
            done.set()
            await sleep(3600)
        await sleep(0)

    monkeypatch.setattr(release_check.asyncio, "sleep", fast)
    task = asyncio.create_task(release_check.run_daily(wanted))
    try:
        await asyncio.wait_for(done.wait(), 5)
    finally:
        task.cancel()
        monkeypatch.setattr(release_check.asyncio, "sleep", sleep)


# --- nobody is asked unless somebody wants it ----------------------------------------------
def test_it_is_off_on_every_installation(tmp_path):
    assert AppConfig().update_check is False
    path = tmp_path / "config.yaml"
    path.write_text("configured: true\ndry_run: false\n", encoding="utf-8")
    assert load_config(path).update_check is False


@pytest.mark.asyncio
async def test_switched_off_nothing_leaves_the_appliance(github, monkeypatch):
    eng = Engine(AppConfig(configured=True))
    monkeypatch.setattr(main, "engine", eng)
    await _spin(monkeypatch, main._release_check_wanted, 5000)
    assert github.requests == []
    await main.api_status()
    await main.api_update_status()
    assert github.requests == []


@pytest.mark.asyncio
async def test_switched_on_it_asks_once_a_day(github, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(release_check.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(main, "engine", Engine(AppConfig(update_check=True)))
    for day in (1, 2, 3):
        await _spin(monkeypatch, main._release_check_wanted, 200)
        assert len(github.requests) == day
        clock[0] += release_check.INTERVAL_S - 1
        await _spin(monkeypatch, main._release_check_wanted, 200)
        assert len(github.requests) == day
        clock[0] += 1


@pytest.mark.asyncio
async def test_the_daily_look_waits_while_there_is_an_outage(github, monkeypatch):
    eng = Engine(AppConfig(update_check=True))
    monkeypatch.setattr(main, "engine", eng)
    monkeypatch.setattr(eng, "_outage_in_progress", lambda: True)
    await _spin(monkeypatch, main._release_check_wanted, 50)
    assert github.requests == []
    monkeypatch.setattr(eng, "_outage_in_progress", lambda: False)
    await _spin(monkeypatch, main._release_check_wanted, 50)
    assert len(github.requests) == 1


@pytest.mark.asyncio
async def test_the_request_says_nothing_about_the_appliance(github):
    await release_check.check()
    [r] = github.requests
    assert (r.method, str(r.url)) == ("HEAD", release_check.RELEASES_URL + "/latest")
    assert r.headers["user-agent"] == "pve-ups" and r.content == b""
    assert set(r.headers) <= {"host", "accept", "accept-encoding", "connection", "user-agent"}


# --- what the answer means ------------------------------------------------------------------
@pytest.mark.parametrize("running, tag, expected", [
    ("4.8.0", "v4.9.0", "4.9.0"),
    ("4.8.0", "v4.8.1", "4.8.1"),
    ("4.9.0", "v4.10.0", "4.10.0"),   # as numbers, not as text
    ("4.8.0", "v4.8.0", None),
    ("4.10.0", "v4.9.0", None),
    ("4.8.0", "v4.7.0", None),        # a build that is ahead of the last release
])
@pytest.mark.asyncio
async def test_only_a_newer_release_is_reported(github, monkeypatch, running, tag, expected):
    monkeypatch.setattr(release_check, "__version__", running)
    github.answer = TAG + tag
    s = await release_check.check()
    assert (s["available"], s["error"]) == (expected, None)
    assert s["latest"] == tag[1:] and s["checked_at"]
    assert s["url"] == (TAG + tag if expected else release_check.RELEASES_URL)


@pytest.mark.parametrize("answer", [
    "https://evil.example/ffind-dev/pve-ups/releases/tag/v9.0.0",
    "https://github.com/someone/pve-ups/releases/tag/v9.0.0",
    TAG + "v9.0.0/../../../../someone/else",
    TAG + "v9.0.0-rc1",
    TAG + "v9.0.0\"><script>",
    TAG + "nightly",
    release_check.RELEASES_URL,
    "",
    httpx.Response(200, headers={"location": TAG + "v9.0.0"}),
    httpx.Response(404),
    httpx.Response(503),
    httpx.ConnectError("name resolution failed"),
    httpx.ReadTimeout("slow"),
    RuntimeError("anything else"),
])
@pytest.mark.asyncio
async def test_any_other_answer_is_an_error_and_never_a_link(github, answer):
    github.answer = answer
    s = await release_check.check()
    assert s["error"] and s["available"] is None
    assert s["url"] == release_check.RELEASES_URL


@pytest.mark.asyncio
async def test_a_server_that_never_answers_is_given_up(github, monkeypatch):
    async def forever():
        await asyncio.sleep(3600)

    monkeypatch.setattr(release_check, "DEADLINE_S", 0.05)
    github.answer = forever
    s = await asyncio.wait_for(release_check.check(), 2)
    assert s["error"] == "no answer in time"


@pytest.mark.asyncio
async def test_a_failed_look_keeps_what_was_known(github):
    await release_check.check()
    github.answer = httpx.ConnectError("offline")
    s = await release_check.check()
    assert s["available"] == "4.9.0" and s["error"]


def test_the_real_client_is_bounded_and_follows_nothing():
    c = real_client()
    assert c.follow_redirects is False and c.timeout.connect == release_check.TIMEOUT_S


# --- the ways in ------------------------------------------------------------------------------
def test_the_button_needs_a_session_and_works_with_the_switch_off(github, monkeypatch):
    eng = Engine(AppConfig(configured=True, ui_password_hash="x"))
    monkeypatch.setattr(main, "engine", eng)
    client = TestClient(main.app)
    assert client.post("/api/update/check").status_code == 401
    assert github.requests == []
    client.cookies.set(main.SESSION_COOKIE, main._serializer(eng.cfg).dumps("ok"))
    assert client.post("/api/update/check").json()["available"] == "4.9.0"
    assert client.get("/api/update/status").json()["check"]["available"] == "4.9.0"
    monkeypatch.setattr(main, "IS_DOCKER", True)
    assert client.get("/api/update/status").json()["check"]["available"] == "4.9.0"


def test_a_monitor_learns_of_a_new_release_only_with_the_daily_check_on(github, monkeypatch):
    eng = Engine(AppConfig(configured=True, ui_password_hash="x"))
    monkeypatch.setattr(main, "engine", eng)
    client = TestClient(main.app)  # no login, like a monitor

    def fields():
        a = client.get("/api/status").json()["appliance"]
        return a["update_check"], a["update_available"], a["update_check_error"]

    monkeypatch.setattr(release_check, "_latest", (4, 9, 0))
    monkeypatch.setattr(release_check, "_error", "no answer in time")
    assert fields() == (False, None, None)
    eng.cfg.update_check = True
    assert fields() == (True, "4.9.0", "no answer in time")
    monkeypatch.setattr(release_check, "_error", None)
    monkeypatch.setattr(release_check, "_latest", main.release_check._parse(main.__version__))
    assert fields() == (True, None, None)
    assert github.requests == [], "reading the status must not ask GitHub"


def test_a_page_from_before_the_switch_does_not_turn_it_off(tmp_path):
    stored = AppConfig(update_check=True)
    old_form = main._sanitized_config(stored)
    old_form.pop("update_check")
    assert main._merge_config(old_form, stored).update_check is True
    assert main._merge_config({**old_form, "update_check": False}, stored).update_check is False
    save_config(stored, tmp_path / "c.yaml")
    assert load_config(tmp_path / "c.yaml").update_check is True


def test_the_engine_knows_nothing_about_it():
    # It must never be able to delay a poll or a shutdown.
    from app import engine, notify

    for module in (engine, notify):
        assert "release_check" not in inspect.getsource(module)


@pytest.mark.asyncio
async def test_the_service_starts_and_stops_the_daily_task(monkeypatch, tmp_path):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def daily(wanted):
        assert wanted is main._release_check_wanted
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    class FakeEngine:
        def __init__(self, cfg): ...
        def start(self): ...
        async def stop(self): ...

    monkeypatch.setattr(release_check, "run_daily", daily)
    monkeypatch.setattr(main, "Engine", FakeEngine)
    monkeypatch.setattr(main, "load_config", AppConfig)
    monkeypatch.setattr(main.db, "init_db", lambda: None)
    monkeypatch.setattr(main, "_ingest_agent_result", lambda: None)
    monkeypatch.setattr(main, "engine", None)
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(cancelled.wait(), 2)
