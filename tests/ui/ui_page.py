"""The one place that knows what the pages look like.

The tests say what an operator does ("open the target host1, set its URL, save") and what
has to come out of it. Where a card sits, what has to be unfolded or clicked first and how
a warning is drawn is decided here, so a redesign changes this file and no expectation.

* ``Ui``     everything that hangs on ids and field classes, which every layout keeps.
* ``OldUi``  4.7.x: all cards below one another in folding <details>, native confirm().
* ``NewUi``  the redesign, in ui_new.py: a list on the left, one visible page per entry.

PVE_USV_UI=old|new picks one; the folder it operates is PVE_USV_WEB. Interaction is done the way a user
does it — on visible elements, never by calling page functions; JavaScript is evaluated
for reading only.
"""

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from playwright.sync_api import Error as PlaywrightError

PLACEHOLDER = "**********"

# How long to wait for anything. Generous: a passing run never uses it up, and a busy CI
# machine must not turn into a failed test.
TIMEOUT_S = 15.0

LAYOUT = os.environ.get("PVE_USV_UI") or "new"
assert LAYOUT in ("old", "new"), "PVE_USV_UI has to be old or new"
OLD = LAYOUT == "old"


def defect(what: str):
    """Marks a test for a fault of the 4.7 interface that is on record but not decided yet.

    Not strict for a later layout: fixing it is welcome, not demanded by the test.
    """
    return pytest.mark.xfail(strict=OLD, reason=f"open defect: {what}")

# kind -> list container, hidden id field, delete button, message line of a card.
KINDS = {
    "ups": ("#upsList", "u_id", "u_del", "u_msg"),
    "target": ("#hostRows", "h_id", "h_del", "h_msg"),
    "webhook": ("#webhookList", "w_id", "w_del", "w_msg"),
    "email": ("#emailList", "m_id", "m_del", "m_msg"),
}


# --- texts --------------------------------------------------------------------------------
class Texts:
    """The dictionaries of the served web folder, read like tests/test_i18n.py reads them:
    one entry per line.

    The tests name a text by its 4.7 key, which stands for what is being said. A layout
    that says it under another key lists that in its ``KEYS`` ({4.7 key: its own key, or a
    function of (texts, **params) where one sentence became two}).
    """

    _LINE = re.compile(r'^\s*("[^"]+"):\s*(".*"),?\s*(?://.*)?$', re.MULTILINE)

    def __init__(self, web_dir: Path, lang: str, keys: dict):
        self.lang, self.keys = lang, keys
        src = (web_dir / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
        self.entries = {json.loads(k): json.loads(v) for k, v in self._LINE.findall(src)}

    def __call__(self, key: str, **params) -> str:
        own = self.keys.get(key, key)
        if callable(own):
            return own(self, **params)
        text = self.entries[own]
        for name, value in params.items():
            text = text.replace("{" + name + "}", str(value))
        return text

    def pattern(self, key: str, **params) -> str:
        """The text as a regex; placeholders not given match anything."""
        out = re.escape(self.entries[self.keys.get(key, key)])
        for name, value in params.items():
            out = out.replace(re.escape("{" + name + "}"), re.escape(str(value)))
        return re.sub(r"\\\{\w+\\\}", ".+?", out)


@dataclass
class Saved:
    """What pressing "Save" led to."""

    payload: Optional[dict]   # the posted configuration, None if nothing was sent
    message: str              # what the save bar says afterwards
    ok: bool


@dataclass
class Banner:
    state: str      # key of Ui.BANNERS
    severity: str   # "crit" | "warn"
    text: str


# --- one entry ----------------------------------------------------------------------------
class Card:
    """One UPS, target or channel in the settings, addressed by its stable id."""

    def __init__(self, ui: "Ui", kind: str, entry_id: str):
        self.ui, self.kind, self.id = ui, kind, entry_id
        box, id_cls, self._del, self._msg = KINDS[kind]
        # XPath, not :has(): Playwright evaluates the latter itself, and that costs more per
        # step than everything else a step does.
        self.root = ui.page.locator(
            f"xpath=//*[@id='{box[1:]}']/*[.//input[contains(@class,'{id_cls}')"
            f" and @value='{entry_id}']]")

    def field(self, cls: str):
        return self.root.locator("." + cls)

    def open(self) -> "Card":
        self.ui.open_entry(self)
        return self

    def set(self, cls: str, value) -> "Card":
        self.open()
        self.ui.enter(self.field(cls), value)
        return self

    def type_into(self, cls: str, text: str) -> "Card":
        """Key by key, for fields that react while they are being typed into."""
        self.open()
        self.ui.reveal(self.field(cls))
        self.field(cls).press_sequentially(text)
        return self

    def set_all(self, **values) -> "Card":
        for cls, value in values.items():
            self.set(cls, value)
        return self

    def value(self, cls: str) -> str:
        return self.field(cls).input_value()

    def checked(self, cls: str) -> bool:
        return self.field(cls).is_checked()

    def enabled(self, cls: str) -> bool:
        return self.field(cls).is_enabled()

    def options(self, cls: str) -> list[str]:
        return self.field(cls).locator("option").evaluate_all("els => els.map(e => e.value)")

    def visible(self, cls: str) -> bool:
        """Whether the operator can get at this field or note (folded sections count)."""
        self.open()
        self.ui.reveal(self.field(cls))
        return self.field(cls).is_visible()

    def text(self, cls: str) -> str:
        return self.field(cls).inner_text().strip() if self.visible(cls) else ""

    def title(self) -> str:
        """The name the entry goes by in the settings, with its star and state."""
        return self.ui.entry_title(self)

    def click(self, cls: str) -> "Card":
        self.open()
        self.ui.reveal(self.field(cls))
        self.field(cls).click()
        return self

    def message(self) -> str:
        """The result line next to the test button, once the test has answered."""
        line = self.field(self._msg)
        self.ui.wait_for(lambda: line.inner_text().strip() not in ("", self.ui.t("msg.testing")))
        return line.inner_text().strip()

    def details(self) -> str:
        """What a test found out beyond its result; only what is on screen without a click."""
        shown = self.root.locator(".u_diag, .h_diag")
        return "\n".join(d.inner_text() for d in shown.all() if d.is_visible())

    def suggestion(self):
        """The offer inside the result line, e.g. to take over a corrected node name."""
        return self.field(self._msg).locator("a, button")

    def remove(self) -> None:
        self.click(self._del)

    # feeds of a target: UPS id -> ticked
    def feeds(self) -> dict[str, bool]:
        return dict(self.field("h_feed").evaluate_all("els => els.map(e => [e.value, e.checked])"))

    def feed_names(self) -> list[str]:
        return [t.strip() for t in self.root.locator(".h_feeds label").all_text_contents()]

    def set_feed(self, ups_id: str, on: bool) -> "Card":
        self.open()
        self.ui.enter(self.root.locator(f'.h_feed[value="{ups_id}"]'), on)
        return self


# --- the page -------------------------------------------------------------------------------
class Ui:
    CARD = Card
    # 4.7 key -> the key this layout uses for the same statement, see Texts.
    KEYS: dict = {}
    # Banner texts of the overview -> the state they stand for. A redesign that words them
    # with new keys changes this table, not the tests.
    BANNERS = {
        "banner.trig": "triggered",
        "banner.outage": "battery",
        "banner.restoredUnconfirmed": "held",
        "banner.unreachCountdown": "unreachable-countdown",
        "banner.unreachCommLoss": "unreachable-comm-loss",
        "banner.unreachAlarm": "unreachable",
        "banner.dryRun": "dry-run",
    }
    # Facts of the overview -> where they are shown.
    FACTS = {"state": "#d_state", "mode": "#d_mode", "triggered": "#d_trig",
             "reason": "#d_reason", "countdown": "#d_countdown", "notifications": "#d_notif",
             "clusters": "#clusterStateHelp", "action": "#actionMsg"}

    def __init__(self, page, base: str, web_dir: Path, lang: str):
        self.page, self.base, self.lang = page, base, lang
        self.t = Texts(web_dir, lang, self.KEYS)
        self.requests: list[tuple[str, str, object]] = []
        self.expect_http_errors = False
        self._problems: list[str] = []
        self._status_count = 0
        page.on("request", self._on_request)
        page.on("console", self._on_console)
        page.on("pageerror", lambda exc: self._problems.append(f"script error: {exc}"))

    # -- bookkeeping -----------------------------------------------------------------------
    def _on_request(self, req):
        if req.url.startswith(("data:", "blob:")):
            return
        if not req.url.startswith(self.base + "/"):
            self._problems.append(f"request to another origin: {req.url}")
            return
        path = req.url[len(self.base):]
        body = None
        if req.method == "POST" and path == "/api/config":
            body = req.post_data_json
        self.requests.append((req.method, path, body))

    def _on_console(self, msg):
        if msg.type == "error":
            # Chrome logs every 4xx answer; only tests that provoke one may have it.
            if msg.text.startswith("Failed to load resource") and self.expect_http_errors:
                return
            self._problems.append(f"console error: {msg.text}")
        elif "i18n: missing key" in msg.text:
            self._problems.append(f"missing translation: {msg.text}")

    def problems(self) -> list[str]:
        return self._problems

    def sent(self, method: str, path: str) -> int:
        return sum(1 for m, p, _ in self.requests if m == method and p == path)

    def wait_for(self, condition, what: str = "condition", timeout: float = TIMEOUT_S) -> None:
        """Wait until ``condition()`` holds; driven by the page's own events, no fixed sleep."""
        end = time.monotonic() + timeout
        while True:
            try:
                if condition():
                    return
                self.page.evaluate("() => new Promise(requestAnimationFrame)")
            except PlaywrightError as exc:
                # The page is just being replaced by the next one (login, logout, reload).
                if "context was destroyed" not in str(exc):
                    raise
            assert time.monotonic() < end, f"timeout waiting for: {what}"

    def wait_request(self, method: str, path: str, already: int) -> None:
        self.wait_for(lambda: self.sent(method, path) > already, f"{method} {path}")

    # -- getting in ------------------------------------------------------------------------
    def goto(self) -> None:
        self.page.goto(self.base + "/")
        self.wait_ready()

    def wait_ready(self) -> None:
        """The start view is on screen; the overview with its first status drawn."""
        self.page.locator("#login:visible, #firstrun:visible, #navStatus:visible").first.wait_for()

    def screen(self) -> str:
        for name in ("login", "firstrun", "dashboard", "history", "simulation", "settings"):
            if self.page.locator("#" + name).is_visible():
                return name
        return ""

    def login(self, password: str) -> None:
        self.page.locator("#loginPw").fill(password)
        self.page.locator("#loginPw").press("Enter")

    def login_error(self) -> str:
        err = self.page.locator("#loginErr")
        self.wait_for(lambda: err.inner_text().strip(), "login error")
        return err.inner_text().strip()

    def set_first_password(self, password: str) -> None:
        self.page.locator("#newPw").fill(password)
        self.page.locator("#setPwBtn").click()

    def first_run_error(self) -> str:
        err = self.page.locator("#firstErr")
        self.wait_for(lambda: err.inner_text().strip(), "first run error")
        return err.inner_text().strip()

    def logout(self) -> None:
        self.page.locator("#logoutBtn").click()

    # -- moving around ---------------------------------------------------------------------
    def request_view(self, view: str) -> None:
        """Ask for a view without expecting to get it."""
        self.page.locator(f'#mainNav [data-view="{view}"]').click()

    def show(self, view: str) -> None:
        self.request_view(view)
        self.page.locator("#" + view).wait_for()

    def overflow(self) -> int:
        """By how many pixels the page can be scrolled sideways."""
        return self.page.evaluate("() => document.documentElement.scrollWidth - innerWidth")

    def view_offered(self, view: str) -> bool:
        return self.page.locator(f'#mainNav [data-view="{view}"]').is_visible()

    def open_settings(self) -> "Ui":
        # The page is only shown once the configuration has been read and drawn. Already
        # there: nothing to click, and in 4.7 a click would draw the form anew underneath.
        if self.screen() != "settings":
            self.show("settings")
        return self

    # -- entries -----------------------------------------------------------------------------
    def ids(self, kind: str) -> list[str]:
        box, id_cls, *_ = KINDS[kind]
        return self.page.locator(f"{box} .{id_cls}").evaluate_all("els => els.map(e => e.value)")

    def card(self, kind: str, entry_id: Optional[str] = None) -> Card:
        """An entry by id; without one, the only entry of its kind."""
        if entry_id is None:
            [entry_id] = self.ids(kind)
        return self.CARD(self, kind, entry_id)

    def add_entry(self, kind: str) -> Card:
        before = self.ids(kind)
        self.press_add(kind)
        [new] = [i for i in self.ids(kind) if i not in before]
        return self.CARD(self, kind, new)

    # -- fields ------------------------------------------------------------------------------
    def enter(self, loc, value) -> None:
        """Type, choose or tick — whatever the control is."""
        self.reveal(loc)
        tag, kind = loc.evaluate("e => [e.tagName, e.type]")
        if tag == "SELECT":
            loc.select_option(value)
        elif kind == "checkbox":
            if loc.is_visible():
                loc.set_checked(value)
            elif loc.is_checked() != value:  # drawn as a switch: the label is the control
                loc.locator("xpath=ancestor::label[1]").click()
            assert loc.is_checked() == value
        else:
            loc.fill(str(value))

    def reveal(self, loc) -> None:
        """Unfold the sections around an element, outermost first."""
        while True:
            fold = loc.locator("xpath=ancestor::details[not(@open)]").first
            if not fold.count():
                return
            head = fold.locator("xpath=./summary")
            if not head.is_visible():
                return
            head.click(position={"x": 6, "y": 6})  # left edge: a help link sits further right

    def _setting(self, field_id: str):
        loc = self.page.locator("#" + field_id)
        self.open_page_of(loc)
        return loc

    def set(self, field_id: str, value) -> "Ui":
        self.enter(self._setting(field_id), value)
        return self

    def value(self, field_id: str) -> str:
        return self.page.locator("#" + field_id).input_value()

    def checked(self, field_id: str) -> bool:
        return self.page.locator("#" + field_id).is_checked()

    def enabled(self, field_id: str) -> bool:
        return self.page.locator("#" + field_id).is_enabled()

    def visible(self, field_id: str) -> bool:
        loc = self._setting(field_id)
        self.reveal(loc)
        return loc.is_visible()

    def text(self, field_id: str) -> str:
        loc = self._setting(field_id)
        self.reveal(loc)
        return loc.inner_text().strip() if loc.is_visible() else ""

    def click(self, field_id: str) -> None:
        loc = self._setting(field_id)
        self.reveal(loc)
        loc.click()

    def options(self, field_id: str) -> list[str]:
        return self.page.locator(f"#{field_id} option").evaluate_all("els => els.map(e => e.value)")

    def form_state(self) -> dict[str, object]:
        """Every control of the settings form and what it holds, typed secrets included."""
        return self.page.locator("#settings").evaluate("""root => {
            const out = {};
            const boxes = {upsList: ".u_id", hostRows: ".h_id", webhookList: ".w_id",
                           emailList: ".m_id"};
            root.querySelectorAll("input, select, textarea").forEach(e => {
                if (e.type === "file") return;
                const box = Object.keys(boxes).find(b => e.closest("#" + b));
                let owner = "";
                if (box) {
                    let card = e;
                    while (card.parentElement.id !== box) card = card.parentElement;
                    owner = card.querySelector(boxes[box]).value + ".";
                }
                let name = owner + (e.id || e.classList[0]);
                if (e.classList.contains("h_feed")) name += "." + e.value;
                out[name] = e.type === "checkbox" ? e.checked : e.value;
            });
            return out;
        }""")

    def chosen(self, field_id: str) -> str:
        """The label of the selected option."""
        return self.page.locator(f"#{field_id}").evaluate("e => e.selectedOptions[0].textContent")

    # -- saving --------------------------------------------------------------------------------
    def save(self) -> Saved:
        posts, reads = self.sent("POST", "/api/config"), self.sent("GET", "/api/update/status")
        self.page.locator("#saveBtn").click()
        bar = self.page.locator("#saveMsg")
        busy = ("", self.t("msg.saving"))
        self.wait_for(lambda: bar.inner_text().strip() not in busy, "answer to a save")
        message = bar.inner_text().strip()
        payload = None
        if self.sent("POST", "/api/config") > posts:
            payload = [b for m, p, b in self.requests if (m, p) == ("POST", "/api/config")][-1]
        ok = message == self.t("msg.saved")
        if ok:
            # The form is drawn again from what the server stored; its last step is asking
            # for the update status. Typing before that would type into the old cards.
            self.wait_request("GET", "/api/update/status", reads)
        return Saved(payload, message, ok)

    def payload(self) -> dict:
        saved = self.save()
        assert saved.payload is not None and saved.ok, f"not saved: {saved.message}"
        return saved.payload

    # -- overview ------------------------------------------------------------------------------
    def banner(self) -> Optional[Banner]:
        loc = self.page.locator("#banner")
        if not loc.is_visible():
            return None
        text = loc.inner_text().strip()
        states = [s for key, s in self.BANNERS.items() if re.match(self.t.pattern(key), text)]
        assert states, f"unknown banner: {text}"
        classes = loc.get_attribute("class").split()
        return Banner(states[0], next((c for c in ("crit", "warn") if c in classes), ""), text)

    def header_status(self) -> str:
        return self.page.locator("#navStatusText").inner_text().strip()

    def fact(self, name: str) -> str:
        loc = self.page.locator(self.FACTS[name])
        return loc.inner_text().strip() if loc.is_visible() else ""

    def action_message(self) -> str:
        """What the overview says about the action just taken, once it is finished."""
        loc = self.page.locator(self.FACTS["action"])
        busy = ("", self.t("msg.selftesting"), self.t("msg.restoringCluster"))
        self.wait_for(lambda: loc.inner_text().strip() not in busy, "answer to an action")
        return loc.inner_text().strip()

    def next_status(self) -> None:
        """Wait until the overview has been drawn from a status newer than now."""
        n = self.sent("GET", "/api/status")
        self.wait_request("GET", "/api/status", n)
        with self.page.expect_response(lambda r: r.url.endswith("/api/status")) as info:
            pass
        info.value.finished()
        self.page.evaluate("() => new Promise(r => setTimeout(r))")

    def settle(self) -> None:
        """One round trip to the server: whatever the page was about to send is recorded."""
        self.page.evaluate("async () => { await new Promise(requestAnimationFrame);"
                           " await (await fetch('/api/session')).json(); }")

    def reload_note(self) -> str:
        loc = self.page.locator("#reloadNote")
        return loc.inner_text().strip() if loc.is_visible() else ""

    def overview_text(self) -> str:
        return self.page.locator("#dashboard").inner_text()

    def reload_page(self) -> None:
        """Follow the offer of the reload note."""
        self.page.locator("#reloadBtn").click()

    def events(self) -> list[str]:
        """The rows of the event log on screen, each as one line of text."""
        rows = self.page.locator("#d_events tr").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    # -- history -------------------------------------------------------------------------------
    def chart_drawn(self) -> bool:
        """Whether the chart shows data; false for an empty frame."""
        return self.page.locator("#h_svg path").count() > 0

    def pick_range(self, key: str) -> None:
        """``key``: 1h, 6h, 24h, 7d, 30d, 90d, all."""
        self.page.locator("#h_range").get_by_role(
            "button", name=self.t("hist.range." + key), exact=True).click()

    def pick_history_ups(self, name: str) -> None:
        self.page.locator("#h_ups").get_by_role("button", name=name, exact=True).click()

    def drag_chart(self, start: float, end: float) -> None:
        """Mark a stretch of the chart; both ends as a share of its width."""
        box = self.page.locator("#h_svg").bounding_box()
        y = box["y"] + min(60, box["height"] / 2)
        self.page.mouse.move(box["x"] + box["width"] * start, y)
        self.page.mouse.down()
        self.page.mouse.move(box["x"] + box["width"] * (start + end) / 2, y)
        self.page.mouse.move(box["x"] + box["width"] * end, y)
        self.page.mouse.up()

    def outages(self) -> list[str]:
        rows = self.page.locator("#h_outages tbody tr").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    def open_replay(self, row: int = 0) -> str:
        """Open the recording of an outage; everything the player shows, as text."""
        self.page.locator("#h_outages tbody tr").nth(row).get_by_role("button").click()
        self.page.locator("#h_replay").wait_for()
        return self.page.locator("#h_replay").inner_text()

    def replay_open(self) -> bool:
        return self.page.locator("#h_replay").is_visible()

    # -- simulation ------------------------------------------------------------------------------
    def sim_set(self, ups_id: str, state: str) -> None:
        """``state``: mains, battery, lost."""
        self.page.locator(f'#simScenario [data-ups="{ups_id}"][data-st="{state}"]').click()

    def sim_steps(self) -> list[str]:
        rows = self.page.locator("#simSteps li").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    def sim_results(self) -> list[str]:
        '''"Why each host": one line per target.'''
        rows = self.page.locator("#simWhy tr").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    # -- files -----------------------------------------------------------------------------------
    def choose_file(self, input_id: str, name: str, content: bytes) -> None:
        self.page.locator("#" + input_id).set_input_files(
            {"name": name, "mimeType": "application/octet-stream", "buffer": content})

    def download(self, field_id: str) -> tuple[str, bytes]:
        """Press a button or link that saves a file: its name and content."""
        with self.page.expect_download() as info:
            self.click(field_id)
        return info.value.suggested_filename, Path(info.value.path()).read_bytes()

    # -- what each layout has to provide ----------------------------------------------------------
    # All of these are called with the settings (or the overview) already on screen, and have
    # to work the way a user does it: by clicking what is visible.

    def open_entry(self, card: Card) -> None:
        """Bring one entry on screen, so that its fields can be filled.

        Called before EVERY step on a card, so it has to be cheap and must do nothing when
        the entry is open already. Sections folded inside the card are ``reveal``'s job,
        which knows <details>.
        """
        raise NotImplementedError

    def entry_is_open(self, card: Card) -> bool:
        """Whether this is an entry the user is looking at right now. Changes nothing."""
        raise NotImplementedError

    def entry_title(self, card: Card) -> str:
        """The name (or its stand-in) this entry goes by in the list of entries.

        Follows what is being typed, unsaved or not, and shows markup in a name as text.
        """
        raise NotImplementedError

    def press_add(self, kind: str) -> None:
        """Add an empty entry of a kind: ups, target, webhook, email.

        Afterwards ``ids(kind)`` holds exactly one id more, at the end, and the new card is
        in the DOM.
        """
        raise NotImplementedError

    def open_page_of(self, loc) -> None:
        """Bring the settings page on screen that holds this element.

        Called with elements outside the settings as well (buttons of the overview, the
        history and the simulation) and with hidden ones: do nothing for the former, and
        do not wait for the element to become visible for the latter.
        """
        raise NotImplementedError

    def invalid_entries(self) -> list[tuple[str, str]]:
        """(kind, id) of every entry marked as faulty; order: ups, target, webhook, email.

        Read after a refused save, and empty again after one that went through. Does not
        change what is on screen.
        """
        raise NotImplementedError

    def invalid_settings(self) -> list[str]:
        """Ids (th_…, selftest_hour, …) of the fields outside the entries marked as faulty."""
        raise NotImplementedError

    def answer(self, accept: bool, action) -> str:
        """Run ``action()``, answer the ONE question it asks, and return its text.

        Returns after the question is gone. Fails if none is asked.
        """
        raise NotImplementedError

    def ups_status(self, name: str) -> str:
        """Everything the overview shows about one UPS, as text.

        Name, source, charge "97 %", runtime "42 min", load, watts, voltage, battery test,
        maker and model, countdown, trigger reason, "incomplete". Tooltips, popups and
        <title>s count: where something is explained is layout, that it is said is not.
        """
        raise NotImplementedError

    def target_status(self, name: str) -> str:
        """Everything the overview shows about one shutdown target, as text.

        Name, shutdown state, last error, AND/OR, node name verdict, "incomplete", lost
        UPS ids, cluster name, "this host". Tooltips and popups count, as above.
        """
        raise NotImplementedError


# --- 4.7.x ---------------------------------------------------------------------------------------
class OldUi(Ui):
    ADD = {"ups": "#addUpsBtn", "target": "#addHostBtn",
           "webhook": "#addWebhookBtn", "email": "#addEmailBtn"}

    def open_entry(self, card):
        self.reveal(card.root)
        if card.root.get_attribute("open") is None:
            card.root.locator("xpath=./summary").click(position={"x": 6, "y": 6})

    def entry_is_open(self, card):
        return card.root.get_attribute("open") is not None and card.root.is_visible()

    def entry_title(self, card):
        self.reveal(card.root)
        return card.root.locator("xpath=./summary").inner_text().strip()

    def press_add(self, kind):
        button = self.page.locator(self.ADD[kind])
        self.reveal(button)
        button.click()

    def open_page_of(self, loc):
        pass  # everything is on one page

    def invalid_entries(self):
        out = []
        for kind, (box, id_cls, *_) in KINDS.items():
            out += [(kind, i) for i in self.page.locator(f"{box} > .invalid .{id_cls}")
                    .evaluate_all("els => els.map(e => e.value)")]
        return out

    def invalid_settings(self):
        return self.page.locator("#settings input.invalid[id]").evaluate_all(
            "els => els.map(e => e.id)")

    def answer(self, accept, action):
        asked = []

        def on_dialog(dialog):
            asked.append(dialog.message)
            dialog.accept() if accept else dialog.dismiss()

        self.page.on("dialog", on_dialog)
        try:
            action()
            self.wait_for(lambda: asked, "a question before the action")
        finally:
            self.page.remove_listener("dialog", on_dialog)
        [text] = asked
        return text

    def ups_status(self, name):
        card = self.page.locator("#d_ups_grid .ups-card").filter(
            has=self.page.locator("h3", has_text=re.compile(rf"^\s*{re.escape(name)}")))
        return _text_with_titles(card)

    def target_status(self, name):
        row = self.page.locator("#d_hosts tr").filter(
            has=self.page.locator("td:first-child", has_text=re.compile(rf"^\s*{re.escape(name)}\b")))
        return _text_with_titles(row)


def _text_with_titles(loc) -> str:
    """The text of an element plus its tooltips: where a sentence is explained is layout."""
    return loc.evaluate(
        "e => [e.innerText, ...[...e.querySelectorAll('[title]')].map(x => x.title)].join('\\n')")


def make_ui(page, base: str, web_dir: Path, lang: str) -> Ui:
    if OLD:
        return OldUi(page, base, web_dir, lang)
    from ui_new import NewUi

    return NewUi(page, base, web_dir, lang)
