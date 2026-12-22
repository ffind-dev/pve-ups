"""The adapter for the redesigned interface. See ui_page.py for what each method promises."""

import re

from ui_page import KINDS, Banner, Card, Ui


def _refused(key):
    """"<entry>: <what is missing>", the way a refused save words it."""
    return lambda t, who: f"{who}: {t(key)}"


def _done(key, **names):
    """A result line. The tick is an icon now, which Card.message() and text() spell out."""
    return lambda t, **params: "✓ " + t(key, **{names.get(k, k): v for k, v in params.items()})


def _renamed(key, **names):
    """The same statement with other names for its placeholders."""
    return lambda t, **params: t(key, **{names.get(k, k): v for k, v in params.items()})


def _source(t, src):
    return t("ups.srcMains" if src == "mains" else "ups.srcBattery")


class NewCard(Card):
    def message(self) -> str:
        line = self.field(self._msg)
        self.ui.wait_for(lambda: line.get_attribute("data-state") in ("ok", "bad"), "an answer")
        # Without the time it was tested at. An offer or a remark behind the result counts.
        parts = line.evaluate("""e => [...e.childNodes]
            .filter(n => !(n.nodeType === 1 && n.matches('.when, .fmsg, svg')))
            .map(n => n.textContent.trim()).filter(Boolean)""")
        return self.ui.signed(line, " ".join(parts))

    def suggestion(self):
        return self.field(self._msg).locator(".nodefix")

    def details(self) -> str:
        # What must not be overlooked stands next to the result, the rest below it.
        remarks = self.field(self._msg).locator(".fmsg").all_inner_texts()
        return "\n".join([*remarks, super().details()])

    def remove(self) -> None:
        # Deleting a stored entry asks first; one that was only just added goes at once.
        asked = []

        def on_dialog(dialog):
            asked.append(dialog.message)
            dialog.accept()

        name = self.root.locator("h1").inner_text().strip()
        self.ui.page.on("dialog", on_dialog)
        try:
            super().remove()
        finally:
            self.ui.page.remove_listener("dialog", on_dialog)
        assert asked in ([], [self.ui.t("confirm.remove", name=name)])


class NewUi(Ui):
    KEYS = {
        "chip.battery": "state.ups_battery",
        "chip.mains": "state.ups_mains",
        "chip.trig": "login.status_triggered",
        "chip.unreach": "state.ups_unreachable",
        "ups.srcMains": "state.ups_mains",
        "ups.srcBattery": "state.ups_battery",
        "ups.incomplete": "state.ups_incomplete",
        "ups.none": "banner.no_ups.title",
        "ups.countdown": lambda t: t("course.trigger_by").split("{time}")[1].strip(),
        "hosts.none": "banner.no_target.title",
        "hosts.incomplete": "state.target_incomplete",
        "hosts.staleFeed": "state.target_no_ups",
        "hosts.thisChipTitle": "tip.this",
        "state.engine.ON_BATTERY": "state.ups_battery",
        "state.engine.SHUTTING_DOWN": "login.status_triggered",
        # Not just "ready": the page says which UPS still carries the target.
        "state.shutdown.idle": lambda t: t("state.target_other_feed", ups="UPS-B"),
        "state.shutdown.sent": "state.target_sent",
        "state.shutdown.failed": "state.target_failed",
        "banner.trig": "banner.triggered.text",
        "banner.outageTriggered": lambda t, m: t("banner.triggered.waiting", ups="UPS-A"),
        "cluster.selfOnCeph": "app.cluster_on_ceph",
        "cluster.selfUnknown": "app.cluster_self_unknown",
        "notif.deadChip": lambda t, n: t(
            "app.notif_failed_one" if n == 1 else "app.notif_failed_many", n=n),
        "notif.lastFailed": "warn.last_failed",
        "reload.newVersion": _renamed("banner.new_version.title", v="version"),
        "confirm.clearLog": "confirm.clear_log",
        "host.sshGenConfirm": "confirm.ssh_gen",
        "host.sshHkNone": "warn.hostkey_none",
        "host.sshKeyPasted": "msg.sshkey_pasted",
        "host.sshKeyStored": "msg.sshkey_stored",
        "host.nodeFilled": "msg.node_filled",
        "host.nodeSuggest": "msg.node_suggest",
        "cprobe.missingPrivs": "msg.missing_privs",
        "probe.ok": lambda t, src, batt, min, pct: "✓ " + t(
            "res.ups_ok", source=_source(t, src), battery=batt, minutes=min, percent=pct),
        "probe.fail": lambda t, err: "✗ " + t("res.ups_fail", err=err),
        "probe.missingTriggers": "warn.missing_triggers",
        "th.unreachableHint": lambda t, polls, every, total: t(
            "hint.th_unreachable_alarm_after_polls", polls=polls, total=total),
        # Counted until the first node goes, so without the 40 s that node itself may take.
        "th.clusterTotalHint": lambda t, total: t("warn.cluster_total", total=total - 40),
        "msg.saved": "savebar.saved",
        "msg.saving": "savebar.saving",
        "msg.imported": _done("msg.import_done"),
        "msg.pwChanged": _done("msg.pw_changed"),
        "upd.applied": _done("msg.upd_applied", v="version"),
        "upd.uploaded": _renamed("msg.upd_uploaded", v="version"),
        "upd.sameVersion": _renamed("warn.upd_same_version", v="version"),
        # Entries without a name go by what they are, not by their position.
        "save.cardNo": lambda t, n: t("nav.unnamed" if n == 1 else "nav.new_ups"),
        "save.needUps": _refused("err.u_empty"),
        "save.needUpsHost": _refused("err.u_host"),
        "save.needUpsName": _refused("err.u_ups_name"),
        "save.needHostName": _refused("err.h_name"),
        "save.needHostUrl": _refused("err.h_url"),
        "save.needHostToken": _refused("err.h_token_id"),
        "save.needHostSecret": _refused("err.h_token_secret"),
        "save.needSshHost": _refused("err.h_ssh_host"),
        "save.needSshUser": _refused("err.h_ssh_user"),
        "save.needSshKey": _refused("err.h_ssh_key"),
        "save.needSshPw": _refused("err.h_ssh_pw"),
        "save.needSshCmd": _refused("err.h_ssh_cmd"),
        "save.needSshHostKey": _refused("err.h_ssh_hostkey"),
        "save.needWebhookUrl": _refused("err.w_url"),
    }
    STATES = ("triggered", "battery", "held", "unreachable-countdown", "unreachable-comm-loss",
              "unreachable", "dry-run")
    FACTS = {"notifications": '[data-fact="notifications"]', "clusters": '[data-fact="cluster"]',
             "action": "#actionMsg"}
    # Lines that say what a button did: their icon stands for the ✓ and ✗ of the texts.
    RESULTS = ("backupMsg", "updateMsg", "pwMsg")
    CARD = NewCard

    @staticmethod
    def signed(line, text: str) -> str:
        sign = {"ok": "✓ ", "bad": "✗ "}.get(line.get_attribute("data-state") or "", "")
        return sign + text if text else ""

    IDS = {"th_unreachable_hint": "th_unreachable_alarm_after_polls_h .hint-t"}

    def _setting(self, field_id):
        loc = super()._setting(self.IDS.get(field_id, field_id))
        if "hint-t" in (loc.get_attribute("class") or "").split():
            # A hint is on screen while its field is in use.
            loc.locator("xpath=ancestor::*[contains(@class,'field')][1]").locator("input, select").first.focus()
        return loc

    def text(self, field_id):
        text = super().text(field_id)
        return self.signed(self.page.locator("#" + field_id), text) if field_id in self.RESULTS else text

    def set_first_password(self, password):
        # Typed twice: at this point nobody can recover from a typing error.
        self.page.locator("#newPw2").fill(password)
        super().set_first_password(password)

    def reveal(self, loc):
        super().reveal(loc)
        # An own key is the exception, so its field only opens on request.
        if not loc.is_visible() and "h_ssh_paste" in (loc.get_attribute("class") or "").split():
            loc.locator("xpath=ancestor::*[contains(@class,'entry')][1]").locator(".h_ssh_pastebtn").click()

    def wait_ready(self):
        self.page.locator("#login:visible, #firstrun:visible, #navMode:visible").first.wait_for()

    # -- overview ------------------------------------------------------------------------------
    def banner(self):
        """The most urgent one. Its text is the sentence, its countdown in plain seconds."""
        loc = self.page.locator("#banner")
        if not loc.is_visible():
            return None
        state = loc.get_attribute("data-state")
        if state not in self.STATES:
            return None  # a note about one entry or channel, not the state of the appliance
        classes = loc.get_attribute("class").split()
        # Dry-run is drawn as information: it is a state somebody chose.
        severity = "crit" if "t-crit" in classes else "warn" if {"t-hot", "t-info"} & {*classes} else ""
        text = loc.locator(".bmsg").inner_text().strip()
        if state == "triggered":  # "Reason: ... · 1 of 2 targets failed"
            reason = self.t("banner.trig", reason="")
            text = next((p for p in text.split(" · ") if p.startswith(reason)), text)
        return Banner(state, severity, _in_seconds(text))

    def header_status(self):
        # On mains the header has nothing to add; it only says whether the appliance is armed.
        assert self.page.locator("#navModeText").inner_text().strip()
        if not self.page.locator("#navStatus").is_visible():
            return self.t("chip.mains")
        return super().header_status()

    def fact(self, name):
        busy = self.page.locator("#navStatus")
        state = busy.get_attribute("data-state") if busy.is_visible() else ""
        if name == "state":
            return self.header_status()
        if name == "triggered":
            return self.t("common.yes" if state == "triggered" else "common.no")
        if name in ("reason", "countdown"):
            text = self.banner().text
            return text.removeprefix(self.t("banner.trig", reason="")) if name == "reason" else text
        loc = self.page.locator(self.FACTS[name])
        if name == "action":
            return self.signed(loc, super().fact(name))
        if name == "notifications" and "t-hot" not in (loc.get_attribute("class") or ""):
            return ""  # "all arrived" is said as well, but is no finding
        return " ".join(loc.all_inner_texts())

    def ups_status(self, name):
        return self._supply_text(".ups", ".ucard", name)

    def target_status(self, name):
        return self._supply_text(".line:not(.top)", ".who button", name)

    def _supply_text(self, box, button, name):
        """Card or line, its tooltips, and the window with the details behind it."""
        card = self.page.locator("#ovSupply " + box).filter(has=self.page.locator(
            button + " b", has_text=re.compile(rf"^\s*{re.escape(name)}(\s|$)")))
        card.locator(button).click()
        pop = self.page.locator(".pop")
        pop.wait_for()
        text = card.evaluate(
            "e => [e.innerText, ...[...e.querySelectorAll('[data-tip]')].map(x => x.dataset.tip)].join('\\n')")
        self.page.keyboard.press("Escape")
        pop.wait_for(state="detached")
        return text

    def reload_page(self):
        self.page.locator("#reloadNote .b-act").click()

    # -- history and simulation --------------------------------------------------------------------
    def sim_steps(self):
        rows = self.page.locator("#simOut .sim-log li").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    def sim_results(self):
        rows = self.page.locator("#simOut .sim-why tbody tr").all_inner_texts()
        return [" ".join(r.split()) for r in rows]

    # -- settings -------------------------------------------------------------------------------------
    def _nav(self, selector):
        """Press something in the list on the left; on a phone it unfolds first."""
        button = self.page.locator(f"#setNav {selector}")
        if not button.is_visible():
            self.page.locator('#setNav [aria-current="page"]').click()
        button.click()

    def _page(self, name):
        if not self.page.locator(f'.entry[data-page="{name}"]').is_visible():
            self._nav(f'[data-page="{name}"]')
        self.page.locator(f'.entry[data-page="{name}"]').wait_for()

    def open_entry(self, card):
        self._page(f"{card.kind}:{card.id}")

    def entry_is_open(self, card):
        return self.page.locator(f'.entry[data-page="{card.kind}:{card.id}"]').is_visible()

    def entry_title(self, card):
        item = self.page.locator(f'#setNav [data-page="{card.kind}:{card.id}"]').text_content()
        head = card.root.locator("h1").text_content().strip()
        assert head in item, "the list and the page disagree about the name"
        return head

    def press_add(self, kind):
        if kind in ("ups", "target"):
            self._nav(f'[data-add="{kind}"]')
        else:
            self._page("notify")
            self.page.locator({"webhook": "#addWebhookBtn", "email": "#addEmailBtn"}[kind]).click()

    def open_page_of(self, loc):
        if self.screen() != "settings":
            return
        name = loc.evaluate("e => (e.closest('.entry') || {dataset: {}}).dataset.page || ''")
        if name:
            self._page(name)

    def invalid_entries(self):
        out = []
        for kind, (box, id_cls, *_) in KINDS.items():
            out += [(kind, i) for i in self.page.locator(f"{box} > .entry:has(.field.bad) .{id_cls}")
                    .evaluate_all("els => els.map(e => e.value)")]
        # The list on the left has to point at the same ones.
        marked = self.page.locator('#setNav .item:has(.flag .t-crit)').evaluate_all(
            "els => els.map(e => e.dataset.page)")
        assert sorted(marked) == sorted(f"{kind}:{i}" for kind, i in out)
        return out

    def invalid_settings(self):
        return self.page.locator(".field.bad :is(input, select)[id]").evaluate_all(
            "els => els.filter(e => ['triggers', 'system'].includes("
            "e.closest('.entry').dataset.page)).map(e => e.id)")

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


def _in_seconds(text: str) -> str:
    """"in 7:36 at the latest" -> "in 456 s at the latest"."""
    def seconds(m):
        total = 0
        for part in m[0].split(":"):
            total = total * 60 + int(part)
        return f"{total} s"

    return re.sub(r"\b\d+(:\d\d)+\b", seconds, text)
