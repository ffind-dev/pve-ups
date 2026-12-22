"""E-mail notification targets (#46): never on the shutdown path, never leaking the password."""

import asyncio
import smtplib
import time

import pytest
from pydantic import SecretStr

from app import db, notify
from app.config import AppConfig, EmailConfig, Notifications
from app.events import EV


class _FakeSMTP:
    """Records the conversation instead of speaking SMTP."""

    log: list = []
    fail: "Exception | None" = None
    delay: float = 0.0

    def __init__(self, host, port, timeout=None, context=None):
        type(self).log.append(("connect", host, port, type(self).__name__))

    def ehlo(self):
        self.log.append(("ehlo",))

    def starttls(self, context=None):
        self.log.append(("starttls",))

    def login(self, user, password):
        self.log.append(("login", user, password))

    def send_message(self, msg):
        if type(self).delay:
            time.sleep(type(self).delay)
        if type(self).fail is not None:
            raise type(self).fail
        self.log.append(("send", msg["Subject"], msg["To"], msg.get("X-PVE-UPS-Event")))
        return {}

    def quit(self):
        self.log.append(("quit",))

    def close(self):
        pass


class _FakeSSL(_FakeSMTP):
    pass


@pytest.fixture(autouse=True)
def _fake_smtp(monkeypatch):
    _FakeSMTP.log = []
    _FakeSMTP.fail = None
    _FakeSMTP.delay = 0.0
    monkeypatch.setattr(notify.smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", _FakeSSL)
    notify._mail_queue.clear()
    notify.MAIL_DELIVERY.clear()
    notify.sync_mail_targets([])
    yield
    notify._mail_queue.clear()
    notify.sync_mail_targets([])


def _target(**kw):
    base = dict(id="ops", enabled=True, host="smtp.example.com", port=587,
                sender="ups@example.com", recipients="a@example.com, b@example.com",
                username="ups", password=SecretStr("pw-123"))
    base.update(kw)
    return EmailConfig(**base)


def test_starttls_login_and_send():
    t = _target()
    msg = notify.build_message(t, EV.TEST_SHUTDOWN("[PVE-UPS] Test shutdown executed"),
                               "body", "warning", {})
    assert notify.send_mail_sync(t, msg) == "accepted by smtp.example.com"
    steps = [s[0] for s in _FakeSMTP.log]
    assert steps == ["connect", "ehlo", "starttls", "ehlo", "login", "send", "quit"]
    send = next(s for s in _FakeSMTP.log if s[0] == "send")
    assert send[2] == "a@example.com, b@example.com" and send[3] == "2010"


def test_implicit_tls_and_no_login_without_a_user():
    t = _target(tls="implicit", port=465, username="")
    notify.send_mail_sync(t, notify.build_message(t, "s", "b", "info", {}))
    assert _FakeSMTP.log[0] == ("connect", "smtp.example.com", 465, "_FakeSSL")
    assert not [s for s in _FakeSMTP.log if s[0] in ("starttls", "login")]


@pytest.mark.asyncio
async def test_notify_only_queues_a_mail_and_never_waits_for_it():
    _FakeSMTP.delay = 1.5  # a slow server
    notif = Notifications(email=[_target()])

    t0 = time.monotonic()
    await notify.notify(notif, "[PVE-UPS] Power outage", "b", {}, db.WARNING)
    assert time.monotonic() - t0 < 0.5, "notify() must not wait for the mail server"

    for _ in range(40):
        if notify.MAIL_DELIVERY.get("ops"):
            break
        await asyncio.sleep(0.1)
    assert notify.MAIL_DELIVERY["ops"]["ok"] is True


@pytest.mark.asyncio
async def test_the_severity_filter_and_disabled_targets_apply():
    notif = Notifications(email=[_target(min_severity="critical"),
                                 _target(id="off", enabled=False)])
    await notify.notify(notif, "s", "b", {}, db.WARNING)
    assert notify.mail_queue_length() == 0


@pytest.mark.asyncio
async def test_a_failing_server_is_reported_once_and_the_mail_is_retried(monkeypatch):
    _FakeSMTP.fail = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    logged = []
    monkeypatch.setattr(db, "log_event", lambda s, b, sev, *a, **k: logged.append((s, b)))
    notif = Notifications(email=[_target()])

    await notify.notify(notif, "s1", "b", {}, db.WARNING)
    await notify.notify(notif, "s2", "b", {}, db.WARNING)
    for _ in range(40):
        if len([s for s in _FakeSMTP.log if s[0] == "connect"]) >= 2:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)

    state = notify.MAIL_DELIVERY["ops"]
    assert state["ok"] is False and state["error"] == "login refused (535)"
    assert len(logged) == 1 and logged[0][0].code == 5021
    assert "pw-123" not in str(logged) and "pw-123" not in str(state)
    assert notify.mail_queue_length() == 2, "both mails wait for their retry"


def test_the_password_is_masked_and_kept_when_the_form_sends_the_placeholder():
    from app.main import _merge_config, _sanitized_config

    cfg = AppConfig(notifications=Notifications(email=[_target()]))
    shown = _sanitized_config(cfg)["notifications"]["email"][0]
    assert shown["password"] == "**********"

    form = {"notifications": {"webhooks": [], "email": [dict(shown)]}}
    merged = _merge_config(form, cfg)
    assert merged.notifications.email[0].password.get_secret_value() == "pw-123"

    # A cached app.js from before 4.5.0 sends no e-mail list: the targets stay.
    merged = _merge_config({"notifications": {"webhooks": []}}, cfg)
    assert merged.notifications.email[0].host == "smtp.example.com"
    assert merged.notifications.email[0].password.get_secret_value() == "pw-123"


def test_an_enabled_incomplete_target_is_named():
    cfg = AppConfig(notifications=Notifications(email=[_target(recipients="")]))
    assert ("E-mail", "ops", "no recipient") in cfg.incomplete_entries()


@pytest.mark.asyncio
async def test_an_incomplete_target_is_a_warning_and_no_failed_shutdown():
    """It used to be reported as CRITICAL, as a host the shutdown cannot reach."""
    from app.engine import Engine

    eng = Engine(AppConfig(notifications=Notifications(email=[_target(recipients="")])))
    events = []

    async def record(ev, body, severity):
        events.append((ev, body, severity))

    eng._emit = record
    await eng._warn_about_incomplete_entries()
    [(_, body, severity)] = [e for e in events if "no recipient" in e[1]]
    assert severity == db.WARNING
    assert "Settings -> Notifications" in body and "shutdown" not in body


@pytest.mark.asyncio
async def test_a_crawling_mail_server_never_holds_the_shared_thread_pool():
    """SMTP runs on a thread of its own. asyncio's default pool also resolves the host
    names of every shutdown request (loop.getaddrinfo) — a mail server that accepts and
    then crawls must never be able to make one of those wait."""
    import threading

    _FakeSMTP.delay = 1.0
    notif = Notifications(email=[_target(id=f"m{i}") for i in range(8)])
    await notify.notify(notif, "[PVE-UPS] Power outage", "b", {}, db.WARNING)
    await asyncio.sleep(0.2)  # the worker is in the middle of the first (slow) send

    names = []
    t0 = time.monotonic()
    await asyncio.gather(*(
        asyncio.to_thread(lambda: names.append(threading.current_thread().name))
        for _ in range(16)
    ))
    assert time.monotonic() - t0 < 0.5, "the shared pool must stay free"
    assert not [n for n in names if n.startswith("pve-usv-mail")]
    notify._mail_queue.clear()


def test_a_mail_error_never_publishes_the_password_or_the_addresses():
    """mail_error() feeds /api/status and event 5021, both public."""
    try:
        "pässwort".encode("ascii")
    except UnicodeEncodeError as exc:
        enc = exc
    text = notify.mail_error(enc)
    assert "ä" not in text and "\\xe4" not in text and "position" not in text
    assert "ASCII" in text

    refused = smtplib.SMTPRecipientsRefused({"a@corp.example": (550, b"no"),
                                             "b@corp.example": (550, b"no")})
    assert notify.mail_error(refused) == "all 2 recipients refused"

    relay = smtplib.SMTPDataError(550, b"<ops@corp.example>: relay denied")
    assert "corp.example" not in notify.mail_error(relay)
    assert "550" in notify.mail_error(relay)
    # The signed-in test button may show the server's words — never an encoding error's.
    assert "relay denied" in notify.mail_error(relay, detail=True)
    assert "ä" not in notify.mail_error(enc, detail=True)

    assert notify.mail_error(RuntimeError("secret pw-123")) == "RuntimeError"


@pytest.mark.asyncio
async def test_queued_mails_follow_the_current_settings():
    _FakeSMTP.fail = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    await notify.notify(Notifications(email=[_target(password=SecretStr("old"))]),
                        "s", "b", {}, db.WARNING)
    for _ in range(40):
        if notify.MAIL_DELIVERY.get("ops"):
            break
        await asyncio.sleep(0.05)
    assert notify.mail_queue_length() == 1  # waiting for its retry

    # The password is corrected: the retry uses the new one.
    _FakeSMTP.fail = None
    notify.sync_mail_targets([_target(password=SecretStr("new"))])
    notify._mail_queue[0]["not_before"] = 0.0
    notify._ensure_mail_worker()
    for _ in range(40):
        if notify.MAIL_DELIVERY["ops"]["ok"]:
            break
        await asyncio.sleep(0.05)
    logins = [s for s in _FakeSMTP.log if s[0] == "login"]
    assert logins[-1][2] == "new" and notify.MAIL_DELIVERY["ops"]["ok"] is True

    # The target is deleted while a mail waits: it is dropped, and no record comes back.
    _FakeSMTP.fail = smtplib.SMTPAuthenticationError(535, b"bad credentials")
    await notify.notify(Notifications(email=[_target()]), "s", "b", {}, db.WARNING)
    for _ in range(40):
        if notify.MAIL_DELIVERY["ops"]["ok"] is False:
            break
        await asyncio.sleep(0.05)
    sends = len([s for s in _FakeSMTP.log if s[0] == "connect"])
    notify.sync_mail_targets([])
    notify.forget_mail_deliveries(set())
    notify._mail_queue[0]["not_before"] = 0.0
    notify._ensure_mail_worker()
    await asyncio.sleep(0.3)
    assert notify.mail_queue_length() == 0
    assert len([s for s in _FakeSMTP.log if s[0] == "connect"]) == sends
    assert "ops" not in notify.MAIL_DELIVERY


@pytest.mark.asyncio
async def test_a_partly_refused_mail_is_not_sent_again(monkeypatch):
    monkeypatch.setattr(_FakeSMTP, "send_message",
                        lambda self, msg: {"b@example.com": (550, b"no")})
    monkeypatch.setattr(db, "log_event", lambda *a, **k: None)
    await notify.notify(Notifications(email=[_target()]), "s", "b", {}, db.WARNING)
    for _ in range(40):
        if notify.MAIL_DELIVERY.get("ops"):
            break
        await asyncio.sleep(0.05)
    assert notify.MAIL_DELIVERY["ops"]["error"] == "1 of 2 recipients refused"
    assert notify.mail_queue_length() == 0, "the others have it already: no retry"


def test_a_mail_says_when_the_event_happened_and_names_its_code():
    from datetime import datetime, timedelta, timezone

    t = _target()
    at = datetime.now(timezone.utc) - timedelta(minutes=12)
    msg = notify.build_message(t, EV.TEST_SHUTDOWN("[PVE-UPS] Test shutdown executed"),
                               "body", "warning", {}, at)
    body = msg.get_content()
    assert "Event: 2010" in body
    local = at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    assert f"Time: {local}" in body
    from email.utils import parsedate_to_datetime
    assert abs((parsedate_to_datetime(msg["Date"]) - at).total_seconds()) < 1


def test_recipients_with_a_display_name_stay_one_address():
    t = _target(recipients="Ops Team <ops@example.com>; b@example.com",
                sender="PVE-UPS <ups@example.com>")
    assert t.recipients == ["Ops Team <ops@example.com>", "b@example.com"]
    msg = notify.build_message(t, "s", "b", "info", {})
    assert msg["Message-ID"].endswith("@example.com>")
    # The plain form keeps working, whitespace included.
    assert _target(recipients="a@x.example b@y.example").recipients == [
        "a@x.example", "b@y.example"]
