"""Browser tests: the real appliance behind a real browser, only the devices are faked.

The settings form writes the WHOLE configuration, so a field the page loses is a shutdown
setting that silently falls back to its default. Nothing but a browser can prove that it
does not: the other tests start where the page has already sent its payload.

The FastAPI app runs in a uvicorn thread without its lifespan, so no engine loop polls
anything. Every test gets its own Engine and its own config file, event log, history and
agent queue in tmp_path. Endpoints that would talk to a device (UPS, Proxmox, SSH, mail
server, the root agent) are answered in the browser by ``Devices``; everything else is the
real server.

PVE_USV_WEB          serve another copy of app/web (an older UI, a mutated one)
PVE_USV_UI           old | new (default): which adapter operates it, see ui_page.py
PVE_USV_REGEN_GOLDEN rewrite tests/ui/golden/ — only for an intended change of the payload
"""

import copy
import json
import os
import threading
import time
import types
from pathlib import Path

import pytest

from app import config as config_mod
from app import db, main, notify, trace
from app.config import AppConfig, _to_serialisable, load_config, save_config
from app.engine import Engine

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # the test modules skip themselves (pytest.importorskip)
    PlaywrightError = sync_playwright = None

ROOT = Path(__file__).resolve().parents[2]
COMPAT = ROOT / "tests" / "compat"
WEB_DIR = Path(os.environ.get("PVE_USV_WEB") or ROOT / "app" / "web").resolve()

LOCALES = {"en": "en-US", "de": "de-DE", "it": "it-IT"}

# A login that is never typed: the tests set the session cookie themselves, because one
# argon2 verification per test would cost more than the test.
FAKE_HASH = "$argon2id$v=19$m=65536,t=3,p=4$bm90LXVzZWQ$bm90LXVzZWQ"


def pytest_collection_modifyitems(items):
    # This hook sees the items of the whole run, not only those of this folder.
    here = Path(__file__).resolve().parent
    for item in items:
        if here in item.path.resolve().parents:
            item.add_marker("ui")


# --- the server -------------------------------------------------------------------------
@pytest.fixture(scope="session")
def server_url():
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        main.app, host="127.0.0.1", port=0, lifespan="off", log_level="warning",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(timeout=5)


def _rebind_defaults(monkeypatch, module, old, new):
    """Point every ``path=<default>`` of a module at another file.

    The defaults are bound at import time, so patching the module constant alone would
    leave the functions writing to the real data directory.
    """
    for fn in list(vars(module).values()):
        if isinstance(fn, types.FunctionType) and old in (fn.__defaults__ or ()):
            monkeypatch.setattr(
                fn, "__defaults__", tuple(new if d == old else d for d in fn.__defaults__)
            )


class Appliance:
    """The server side of one test: its engine and the config file the page writes."""

    def __init__(self, monkeypatch, tmp_path):
        self._monkeypatch = monkeypatch
        self.tmp = tmp_path
        self.config_path = tmp_path / "config.yaml"
        self.engine = None

    def start(self, cfg, password_hash=FAKE_HASH) -> "Appliance":
        """``cfg``: an AppConfig, a plain dict, or the stem of a tests/compat fixture."""
        if isinstance(cfg, str):
            cfg = load_config(COMPAT / f"{cfg}.yaml")
        elif isinstance(cfg, dict):
            # Through a file once, like a stored configuration: ids assigned, ranges repaired.
            seed = self.tmp / "seed.yaml"
            save_config(AppConfig.model_validate(copy.deepcopy(cfg)), seed)
            cfg = load_config(seed)
        if not cfg.ui_password_hash:
            cfg.ui_password_hash = password_hash
        save_config(cfg, self.config_path)
        self.engine = Engine(cfg)
        self._monkeypatch.setattr(main, "engine", self.engine)
        return self

    @property
    def cfg(self) -> AppConfig:
        return self.engine.cfg

    def stored(self) -> dict:
        """The configuration as it is on disk now, secrets included."""
        return plain(load_config(self.config_path))

    def session_token(self) -> str:
        return main._serializer(self.cfg).dumps("ok")

    def events(self) -> list[dict]:
        return db.recent_events(200)

    def docker(self) -> None:
        self._monkeypatch.setattr(main, "DEPLOYMENT", "docker")
        self._monkeypatch.setattr(main, "IS_DOCKER", True)


def plain(cfg: AppConfig) -> dict:
    # Through JSON once, so comparisons see exactly what a file would hold.
    return json.loads(json.dumps(_to_serialisable(cfg)))


@pytest.fixture
def appliance(monkeypatch, tmp_path):
    _rebind_defaults(monkeypatch, db, db.DB_PATH, tmp_path / "events.db")
    _rebind_defaults(monkeypatch, config_mod, config_mod.CONFIG_PATH, tmp_path / "config.yaml")
    agent = tmp_path / "agent"
    for name, path in {
        "AGENT_DIR": agent, "AGENT_QUEUE": agent / "queue", "AGENT_RESULT": agent / "result.json",
        "AGENT_SEEN": agent / "result.seen", "AGENT_LAST_JOB": agent / "last_job",
        "AGENT_LOG": agent / "agent.log", "UPDATE_DIR": tmp_path / "updates",
    }.items():
        monkeypatch.setattr(main, name, path)
    # Module-wide state of the notification targets, keyed by ids every test reuses.
    monkeypatch.setattr(notify, "DELIVERY", {})
    monkeypatch.setattr(notify, "MAIL_DELIVERY", {})
    monkeypatch.setattr(main, "_SIM_SESSIONS", {})
    # The static mount resolved its folder when app.main was imported.
    monkeypatch.setattr(main, "WEB_DIR", WEB_DIR)
    static = next(r for r in main.app.routes if getattr(r, "name", "") == "web").app
    monkeypatch.setattr(static, "directory", WEB_DIR)
    monkeypatch.setattr(static, "all_directories", [WEB_DIR])
    # tests/conftest.py has moved trace.db already; assert it, a stray write here would
    # land in the real data directory.
    assert Path(trace.TRACE_PATH).parent == tmp_path
    db.init_db()
    return Appliance(monkeypatch, tmp_path)


# --- the devices --------------------------------------------------------------------------
class Devices:
    """Answers for every endpoint that would reach a device, and a record of the calls.

    An endpoint without an answer fails the test: a button that quietly triggers something
    else than it says must not pass unnoticed.
    """

    PATTERNS = ("/api/test/", "/api/cluster/", "/api/selftest/run", "/api/update/",
                "/api/ssh/keygen")

    def __init__(self):
        self.answers = {("GET", "/api/update/status"): (200, {
            "version": main.__version__, "deployment": "lxc", "result": None, "last_job": None,
            "pending": [], "log_tail": None, "agent_drainer": True,
        })}
        self.calls: list[tuple[str, object]] = []
        self.unanswered: list[str] = []

    def answer(self, path: str, data, status: int = 200, method: str = "POST") -> None:
        self.answers[(method, path)] = (status, data)

    def sent(self, path: str) -> list:
        """The bodies posted to one endpoint so far."""
        return [body for p, body in self.calls if p == path]

    def install(self, context, base: str) -> None:
        for prefix in self.PATTERNS:
            context.route(base + prefix + "**" if prefix.endswith("/") else base + prefix,
                          self._handle)

    def _handle(self, route):
        req = route.request
        path = "/" + req.url.split("/", 3)[3].split("?")[0]
        if req.method != "GET":
            try:
                body = req.post_data_json
            except Exception:  # noqa: BLE001 - a file upload is not JSON
                body = "<binary>"
            self.calls.append((path, body))
        status, data = self.answers.get((req.method, path), (599, {"detail": "no answer"}))
        if status == 599:
            self.unanswered.append(f"{req.method} {path}")
            status = 500
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))


@pytest.fixture
def devices():
    return Devices()


# --- the browser ----------------------------------------------------------------------------
@pytest.fixture(scope="session")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright is not installed (pip install -e .[ui])")
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except PlaywrightError as exc:
        pw.stop()
        if "Executable doesn't exist" not in str(exc):
            raise
        pytest.skip("no Chromium for Playwright (playwright install chromium)")
    yield browser
    browser.close()
    pw.stop()


@pytest.fixture
def open_ui(browser, server_url, appliance, devices):
    """Start the page on a configuration: ``ui = open_ui(cfg, lang="de")``.

    At the end of the test every page must have been clean: no script error, no missing
    translation, no request to another origin, no unexpected call to a device.
    """
    from ui_page import TIMEOUT_S, make_ui

    contexts, pages = [], []

    def _open(cfg=None, lang="en", login=True, password_hash=FAKE_HASH, **context_args):
        if cfg is not None:
            appliance.start(cfg, password_hash=password_hash)
        args = {"locale": LOCALES[lang], "timezone_id": "Europe/Berlin",
                "viewport": {"width": 1280, "height": 900}, **context_args}
        context = browser.new_context(**args)
        context.set_default_timeout(TIMEOUT_S * 1000)
        contexts.append(context)
        if login:
            context.add_cookies([{"name": main.SESSION_COOKIE, "url": server_url,
                                  "value": appliance.session_token()}])
        devices.install(context, server_url)
        ui = make_ui(context.new_page(), server_url, WEB_DIR, lang)
        pages.append(ui)
        ui.goto()
        return ui

    yield _open
    problems = [p for ui in pages for p in ui.problems()]
    for context in contexts:
        context.close()
    assert not problems, "\n".join(problems)
    assert not devices.unanswered, f"unexpected device calls: {devices.unanswered}"
