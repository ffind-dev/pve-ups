"use strict";
// The overview: banners, UPS cards with their targets, what happens when, events, the
// appliance itself. Drawn from /api/status every three seconds and only ever showing what
// the engine reports: no forecast of its own, no values of a UPS that does not answer.
// Loaded after app.js. Copyright 2026 Florian Finder

const TYPE_ICONS = { pve: "i-server", pbs: "i-backup", ssh: "i-term" };

// Seconds on battery as the moment it began, in the appliance's time zone.
function batterySince(u) {
  if (u.seconds_on_battery === null || u.seconds_on_battery === undefined) return "";
  return fmtTs(Date.now() / 1000 - u.seconds_on_battery, "hm");
}
const onBattery = (u) => u.power_source === "battery"
  || (u.seconds_on_battery !== null && u.seconds_on_battery !== undefined);

// Colour, icon and word for a UPS. The colour never stands alone.
function upsLook(u) {
  if (u.incomplete) return { tone: "none", icon: "i-alert", text: t("state.ups_incomplete") };
  if (u.triggered) return { tone: "crit", icon: "i-power", text: t("state.ups_triggered") };
  if (!u.reachable) return { tone: "none", icon: "i-nolink", text: t("state.ups_unreachable") };
  if (u.power_source === "battery") {
    const since = batterySince(u);
    return { tone: "hot", icon: "i-bolt", text: since ? t("state.ups_battery_since", { time: since }) : t("state.ups_battery") };
  }
  if (u.power_source === "mains") return { tone: "ok", icon: "i-plug", text: t("state.ups_mains") };
  return { tone: "none", icon: "i-info", text: u.power_source || t("state.ups_unknown") };
}

const known = (v) => v !== null && v !== undefined;

// A reading turns red once it reaches its own threshold on battery, orange on the way.
function level(value, limit, battery) {
  if (!known(value) || !known(limit) || !limit) return "";
  if (value <= limit) return battery ? " t-crit" : " t-hot";
  return battery && value <= limit * 2 ? " t-hot" : "";
}

function upsValues(u) {
  if (!u.reachable) return `<span class="val">${batteryHtml(null)}<span>${esc(t("state.ups_unknown"))}</span></span>`;
  const lim = u.limits || {}, bat = onBattery(u);
  const val = (cls, icon, text, name) =>
    `<span class="val${cls}">${icon}<span>${esc(text)}</span><span class="visually-hidden">${esc(name)}</span></span>`;
  const out = [];
  if (known(u.battery_charge_pct)) {
    out.push(val(level(u.battery_charge_pct, lim.charge_below_percent, bat),
      batteryHtml(u.battery_charge_pct, lim.charge_below_percent), numText(u.battery_charge_pct) + " %", t("ups.charge")));
  }
  if (known(u.runtime_remaining_min)) {
    out.push(val(level(u.runtime_remaining_min, lim.runtime_below_minutes, bat),
      svgIcon("i-clock"), numText(u.runtime_remaining_min) + " min", t("ups.runtime")));
  }
  if (known(u.load_pct)) {
    out.push(val(u.load_pct >= 85 ? " t-hot" : "", svgIcon("i-load"), numText(u.load_pct) + " %", t("ups.load")));
  }
  return out.join("");
}

// A sentence of the dictionary with one value in it set in bold.
function strongText(key, params, name, cls = "") {
  const mark = "\u0001", text = esc(t(key, { ...params, [name]: mark }));
  return text.replace(mark, () => `<b${cls ? ` class="${cls}"` : ""}>${esc(params[name])}</b>`);
}

const latestIn = (seconds) => `<span>${strongText("course.trigger_by", { time: clockText(seconds) }, "time")}</span>`;
const deviceName = (u) => [u.manufacturer, u.model].filter(Boolean).join(" ");

function upsFoot(u) {
  if (u.incomplete) return `<span>${esc(u.incomplete)}</span>`;
  if (u.triggered) return `<span>${esc(u.trigger_reason || "")}</span>`;
  if (known(u.countdown_remaining_s)) {
    const past = u.seconds_on_battery || 0, all = past + u.countdown_remaining_s;
    return `<span class="bar"><i style="width:${all ? Math.min(100, 100 * past / all).toFixed(0) : 0}%"></i></span>`
      + latestIn(u.countdown_remaining_s);
  }
  if (known(u.comm_loss_remaining_s)) return latestIn(u.comm_loss_remaining_s);
  if (!u.reachable) return `<span>${esc(t("val.alarm_only"))}</span>`;
  return `<span>${esc(deviceName(u) || t("src." + (u.type || "snmp")))}</span>`;
}

// Rows of name and value; empty ones are left out.
const dlHtml = (rows) => {
  const r = rows.filter(([, v]) => known(v) && v !== "");
  return r.length ? "<dl>" + r.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") + "</dl>" : "";
};
const sayHtml = (tone, icon, text) => `<p class="say">${toneHtml(tone, icon, text)}</p>`;

// The details window: a body that is refreshed with every status and buttons that stay.
function popParts(box, bodyHtml, actions) {
  if (!box.firstChild) {
    box.innerHTML = '<div class="popbody"></div><div class="popfoot"></div>';
    actions.forEach(([label, icon, run]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn quiet";
      b.innerHTML = svgIcon(icon) + `<span>${esc(label)}</span>`;
      b.onclick = () => { closePop(); run(); };
      box.lastChild.appendChild(b);
    });
  }
  setHtml(box.firstChild, bodyHtml);
}

const BATTERY_STATES = ["normal", "low", "depleted", "unknown"];
const batteryWord = (state) => BATTERY_STATES.includes(state) ? t("battery." + state) : state;

function upsPop(box, id) {
  const u = ((lastStatus && lastStatus.ups) || []).find((x) => x.id === id);
  if (!u) return;
  const lim = u.limits || {}, bat = onBattery(u);
  const row = (name, now, limit, hit) =>
    `<tr${hit ? ' class="hit"' : ""}><td>${esc(name)}</td><td>${esc(now)}</td><td>${esc(limit || t("val.no_trigger"))}</td></tr>`;
  const rows = [];
  if (bat && known(u.seconds_on_battery)) {
    rows.push(row(t("lbl.pop_on_battery"), clockText(u.seconds_on_battery),
      lim.on_battery_seconds && t("val.over_time", { time: clockText(lim.on_battery_seconds) }),
      lim.on_battery_seconds && u.seconds_on_battery >= lim.on_battery_seconds));
  }
  if (u.reachable) {
    if (known(u.runtime_remaining_min)) {
      rows.push(row(t("ups.runtime"), numText(u.runtime_remaining_min) + " min",
        lim.runtime_below_minutes && t("val.below_minutes", { minutes: lim.runtime_below_minutes }),
        bat && lim.runtime_below_minutes && u.runtime_remaining_min <= lim.runtime_below_minutes));
    }
    if (known(u.battery_charge_pct)) {
      rows.push(row(t("ups.charge"), numText(u.battery_charge_pct) + " %",
        lim.charge_below_percent && t("val.below_percent", { percent: lim.charge_below_percent }),
        bat && lim.charge_below_percent && u.battery_charge_pct <= lim.charge_below_percent));
    }
    if (u.battery_status) {
      rows.push(row(t("lbl.pop_battery_state"), batteryWord(u.battery_status), lim.on_battery_low && t("battery.low"),
        bat && ["low", "depleted"].includes(u.battery_status)));
    }
  }
  const watts = !known(u.power_w) ? "" : u.power_estimated
    ? t("val.watts_estimated", { watts: numText(u.power_w, 0) }) : numText(u.power_w, 0) + " W";
  const volts = !known(u.input_voltage) ? "" : known(u.input_voltage_nominal)
    ? t("val.voltage_nominal", { volts: numText(u.input_voltage), nominal: numText(u.input_voltage_nominal) })
    : numText(u.input_voltage) + " V";
  popParts(box,
    (u.incomplete ? sayHtml("crit", "i-alert", t("banner.incomplete_ups", { ups: u.name, what: u.incomplete })) : "")
    + (u.triggered && u.trigger_reason ? sayHtml("crit", "i-power", u.trigger_reason) : "")
    + (!u.reachable && u.error ? sayHtml("hot", "i-nolink", u.error) : "")
    + (rows.length ? `<table><thead><tr><th></th><th>${esc(t("col.now"))}</th><th>${esc(t("col.trigger"))}</th></tr></thead><tbody>${rows.join("")}</tbody></table>` : "")
    + (u.reachable ? dlHtml([[t("ups.load"), known(u.load_pct) ? numText(u.load_pct) + " %" : ""], [t("ups.power"), watts],
      [t("ups.inputVoltage"), volts], [t("ups.testResult"), u.test_result]]) : "")
    + dlHtml([[t("lbl.pop_model"), deviceName(u)],
      [t("cfg.srcType"), t("src." + (u.type || "snmp")) + (u.mib ? ", " + t("mib." + u.mib) : "")],
      [t("lbl.last_answer"), u.last_poll ? fmtTs(u.last_poll, "time") : "–"]]),
    [...(lastStatus.appliance.history_enabled ? [[t("btn.pop_history"), "i-hist", () => openHistoryFor(id)]] : []),
      [t("btn.pop_settings"), "i-set", () => openSettings("ups:" + id)]]);
}

// What an outage means for a target, from its feeds alone: "off" when everything it
// depends on is on battery, "via" while another UPS carries it, "unknown" when that other
// UPS does not answer, "lost" when a silent UPS is all there is, "" otherwise. ``latest``:
// seconds until every condition is met at the latest, null while there is no such limit.
function targetFate(h, byId) {
  const feeds = (h.feeds || []).map((f) => byId[f.id]).filter(Boolean);
  const bad = feeds.filter((u) => u.triggered || onBattery(u));
  const lost = feeds.filter((u) => !bad.includes(u) && !u.reachable);
  const good = feeds.filter((u) => !bad.includes(u) && u.reachable);
  if (!bad.length) return { kind: lost.length ? "lost" : "", lost };
  if (h.ups_policy === "any" || bad.length === feeds.length) {
    const left = bad.map((u) => u.triggered ? 0 : u.countdown_remaining_s);
    if (h.ups_policy === "any") {
      const timed = left.filter(known);
      return { kind: "off", latest: timed.length ? Math.min(...timed) : null };
    }
    return { kind: "off", latest: left.every(known) ? Math.max(...left) : null };
  }
  return good.length ? { kind: "via", good } : { kind: "unknown", lost };
}

const NODE_BAD = ["wrong", "invalid", "proxied"];

// Things that do not stop the shutdown but should be looked at, in words.
function targetHints(h) {
  const out = [];
  if (NODE_BAD.includes(h.node_state)) out.push(t("nodest." + h.node_state) + ". " + t("tip.node_name"));
  if (h.last_test_error) out.push(h.last_test_error);
  return out;
}

function targetState(h, byId, s) {
  if (h.shutdown_state === "failed") return toneHtml("crit", "i-stop", t("state.target_failed"), h.last_error || "");
  if (h.shutdown_state === "sent") {
    return toneHtml("none", "i-power", t("state.target_sent") + (h.last_action_at ? ", " + fmtTs(h.last_action_at, "hm") : ""));
  }
  if (h.incomplete) {
    return toneHtml("crit", "i-alert", t("state.target_incomplete"), t("banner.incomplete_target", { target: h.name, what: h.incomplete }));
  }
  if ((h.stale_ups_ids || []).length) {
    return toneHtml("crit", "i-alert", t("state.target_no_ups"), t("banner.stale_feed", { target: h.name }) + " " + h.stale_ups_ids.join(", "));
  }
  const f = targetFate(h, byId);
  if (h.eligible || f.kind === "off") {
    if (s.appliance.dry_run) return toneHtml("info", "i-flask", t("state.target_due_dry_run"), h.pending_reason || "");
    if (h.eligible) return toneHtml("crit", "i-power", t("state.target_pending"), h.pending_reason || "");
    return toneHtml("hot", "i-power", known(f.latest) ? t("state.target_due", { time: clockText(f.latest) }) : t("state.target_due_untimed"), t("tip.countdown"));
  }
  if (f.kind === "via") return toneHtml("ok", "i-plug", t("state.target_other_feed", { ups: listText(f.good.map((u) => u.name)) }));
  if (f.kind === "lost" || f.kind === "unknown") {
    return toneHtml("hot", "i-alert", t("state.target_feed_unknown", { ups: listText(f.lost.map((u) => u.name)) }));
  }
  const hints = targetHints(h);
  if (hints.length) {
    return toneHtml("hot", "i-alert", h.credentials_ok === false ? t("state.target_login_failed")
      : hints.length > 1 ? t("state.target_hint_many", { n: hints.length })
        : NODE_BAD.includes(h.node_state) ? t("state.target_name") : t("state.target_hint_one"), hints.join(" "));
  }
  if ((s.ups || []).some((u) => onBattery(u) || u.triggered)) return toneHtml("none", "i-check", t("state.target_unaffected"));
  if (h.credentials_ok === true) return toneHtml("ok", "i-check", t("state.target_ready"));
  return toneHtml("none", "i-info", t("state.target_untested"));
}

const clusterText = (name) => t("sim.chip.cluster", { name });

function targetPop(box, id) {
  const s = lastStatus, h = ((s && s.hosts) || []).find((x) => x.id === id);
  if (!h) return;
  const feeds = (h.feeds || []).map((f) => f.name);
  const notes = [
    feeds.length > 1 ? t(h.ups_policy === "any" ? "tip.policy_or" : "tip.policy_and", { target: h.name, ups: listText(feeds) }) : "",
    h.this_host ? t("tip.this") : "", h.cluster ? t("tip.cluster") : ""].filter(Boolean);
  popParts(box,
    (h.last_error ? sayHtml("crit", "i-stop", h.last_error) : "")
    + (h.incomplete ? sayHtml("crit", "i-alert", t("banner.incomplete_target", { target: h.name, what: h.incomplete })) : "")
    + ((h.stale_ups_ids || []).length ? sayHtml("crit", "i-alert", t("banner.stale_feed", { target: h.name }) + " " + h.stale_ups_ids.join(", ")) : "")
    + targetHints(h).map((x) => sayHtml("hot", "i-alert", x)).join("")
    + (h.eligible && h.pending_reason ? sayHtml("crit", "i-power", h.pending_reason) : "")
    + dlHtml([[t("lbl.kind"), t("htype." + (h.type || "pve"))],
      [t("sec.cluster"), h.cluster ? h.cluster_name || t("common.yes") : ""], [t("lbl.h_site"), h.site],
      [t("col.feeds"), feeds.join(", ") || t("hosts.allUps")],
      [t("lbl.h_order"), h.this_host ? t("course.last") : h.order],
      [t("lbl.last_test"), h.last_test_at ? fmtTs(h.last_test_at, "minute") : t("state.target_untested")]])
    + notes.map((x) => `<p class="say muted">${esc(x)}</p>`).join(""),
    [[t("btn.pop_settings"), "i-set", () => openSettings("target:" + id)]]);
}

// --- banners ---------------------------------------------------------------------------
// Members of a cluster can go down together, which this page cannot know in detail: the
// cluster stands for them.
function targetNames(list) {
  const out = [];
  list.forEach((h) => {
    const n = h.cluster ? clusterText(h.cluster_name || h.name) : h.name;
    if (!out.includes(n)) out.push(n);
  });
  return out;
}

// The most urgent state of the whole appliance, in this order: triggered, on battery,
// unreachable. The sign-in page shows the same one, without names of targets or actions.
function stateBanner(s, full = true) {
  const sd = s.shutdown, upses = s.ups || [], hosts = s.hosts || [], dry = s.appliance.dry_run;
  const batt = upses.filter((u) => u.power_source === "battery");
  const lost = upses.filter((u) => !u.reachable && !u.incomplete);
  const timed = (key, seconds, params = {}) => strongText(key, { ...params, time: clockText(seconds) }, "time", "big");
  if (sd.triggered) {
    const failed = hosts.filter((h) => h.shutdown_state === "failed").length;
    const parts = [dry ? t("banner.triggered.dry_run") : "", sd.reason && full ? t("banner.triggered.text", { reason: sd.reason }) : "",
      failed ? t(failed === 1 ? "banner.triggered.failed_one" : "banner.triggered.failed_many", { failed, n: hosts.length }) : ""];
    return { key: "triggered", solid: true, tone: "crit", icon: "i-power", html: parts.filter(Boolean).map(esc).join(" · "),
      title: sd.triggered_at ? t("banner.triggered.title", { time: fmtTs(sd.triggered_at, "hm") }) : t("banner.triggered.title_no_time") };
  }
  if (batt.length) {
    const since = batt.length === 1 ? batterySince(batt[0]) : "";
    const hit = upses.filter((u) => u.triggered);
    const byId = Object.fromEntries(upses.map((u) => [u.id, u]));
    const off = targetNames(hosts.filter((h) => targetFate(h, byId).kind === "off"));
    const left = sd.countdown_remaining_s;
    let html;
    // Some UPS already ask for a shutdown, but no target is due yet: say why it waits.
    if (hit.length) html = esc(t("banner.triggered.waiting", { ups: listText(hit.map((u) => u.name)) }));
    else if (hosts.length && !off.length) html = esc(t("banner.battery.text_other_feed"));
    else if (left === null) html = esc(t("banner.battery.text_no_timer"));
    else if (dry) html = timed("banner.battery.text_dry_run", left);
    else if (!full || !off.length) html = timed("login.status_shutdown", left);
    else html = timed(off.length === 1 ? "banner.battery.text_one" : "banner.battery.text_many", left, { target: off[0], targets: listText(off) });
    return { key: "battery", solid: true, tone: "hot", icon: "i-bolt", html,
      title: batt.length > 1 ? t("banner.battery.many", { n: batt.length })
        : since ? t("banner.battery.title", { ups: batt[0].name, since }) : t("banner.battery.title_no_time", { ups: batt[0].name }) };
  }
  if (lost.length) {
    const title = t(lost.length === 1 ? "banner.unreachable.title" : "banner.unreachable.title_many", { ups: listText(lost.map((u) => u.name)) });
    const action = full ? { label: t("btn.check_ups"), run: () => openSettings("ups:" + lost[0].id) } : null;
    // A timer read back from the state file that no poll of this process has confirmed:
    // it is shown, but it cannot fire, and the countdown is deliberately null.
    const held = upses.filter((u) => u.elapsed_source === "own-unconfirmed");
    if (held.length) {
      return { key: "held", tone: "hot", icon: "i-nolink", title, action,
        html: esc(t("banner.restored", { names: listText(held.map((u) => u.name)) })) };
    }
    const calm = { key: "unreachable", tone: "hot", icon: "i-nolink", title, action,
      html: esc(t(dry ? "banner.unreachable.dry_run" : "banner.unreachable.alarm")) };
    const blind = sd.countdown_remaining_s !== null, left = blind ? sd.countdown_remaining_s : sd.comm_loss_remaining_s;
    if (left === null) return calm;
    return { ...calm, solid: true, key: blind ? "unreachable-countdown" : "unreachable-comm-loss",
      html: dry ? calm.html : timed(blind ? "banner.unreachable.countdown" : "banner.unreachable.comm_loss", left) };
  }
  return null;
}

const channels = (s) => [...(s.webhooks || []).map((c) => ["webhook", c]), ...(s.email || []).map((c) => ["email", c])]
  .filter(([, c]) => c.enabled);
const deadChannels = (s) => channels(s).filter(([, c]) => c.last_delivery_ok === false);

// What else concerns the whole appliance, the most important first.
function notices(s, busy) {
  const a = s.appliance, out = [];
  const add = (key, tone, icon, title, text, [label, run]) =>
    out.push({ key, tone, icon, title, html: esc(text), action: { label: t(label), run } });
  // config_valid: before the first save, dry-run is not a half-finished setup but the
  // correct state, and a new installation should not be greeted with a warning about its
  // own default.
  // During an outage the state banner itself says that nothing will be shut down.
  if (a.dry_run && a.config_valid && !busy) {
    add("dry-run", "info", "i-flask", t("banner.dry_run.title"), t("banner.dry_run.text"), ["btn.arm", () => openSettings("triggers", "s_dry_run")]);
  }
  (s.hosts || []).forEach((h) => {
    const act = ["btn.check_target", () => openSettings("target:" + h.id)];
    if (h.incomplete) add("incomplete", "crit", "i-alert", "", t("banner.incomplete_target", { target: h.name, what: h.incomplete }), act);
    if ((h.stale_ups_ids || []).length) add("stale-feed", "crit", "i-alert", "", t("banner.stale_feed", { target: h.name }), act);
  });
  (s.ups || []).filter((u) => u.incomplete).forEach((u) => add("incomplete", "crit", "i-alert", "",
    t("banner.incomplete_ups", { ups: u.name, what: u.incomplete }), ["btn.check_ups", () => openSettings("ups:" + u.id)]));
  if (busy) return out;
  (s.clusters || []).filter((c) => c.needs_recovery).forEach((c) => add("cluster", "hot", "i-cluster", "",
    t("banner.cluster_prepared", { cluster: c.name }), ["btn.restore_cluster", () => $("restoreClusterBtn").click()]));
  const dead = deadChannels(s);
  if (dead.length) {
    add("notify", "hot", "i-bell", t("banner.notif_failed.title", { names: listText(dead.map(([, c]) => c.name || c.id)) }),
      t("banner.notif_failed.text"), ["btn.check_channel", () => openSettings(`${dead[0][0]}:${dead[0][1].id}`)]);
  }
  const back = mainsBack(s);
  if (back) out.push(back);
  return out;
}

// "Mains is back" comes from the event log, the only place that knows when.
let mainsBackHidden = "";
function mainsBack(s) {
  const i = lastEvents.findIndex((x) => x.code === 1002 || x.code === 1001), e = lastEvents[i];
  if (!e || e.code !== 1002 || mainsBackHidden === e.ts) return null;
  const at = new Date(e.ts).getTime();
  if (Date.now() - at > 3600e3 || (s.hosts || []).some((h) => h.shutdown_state !== "idle")) return null;
  const id = (e.params || {}).ups, u = (s.ups || []).find((x) => x.id === id);
  const gone = lastEvents.slice(i).find((x) => x.code === 1001 && (x.params || {}).ups === id);
  const minutes = gone && Math.max(1, Math.round((at - new Date(gone.ts).getTime()) / 60000));
  return { key: "mains-back", tone: "ok", icon: "i-plug", title: t("banner.mains_back.title", { time: fmtTs(e.ts, "hm") }),
    html: u && gone ? esc(t("banner.mains_back.none", { ups: u.name, minutes })) : "",
    close: () => { mainsBackHidden = e.ts; if (lastStatus) renderOverview(lastStatus); } };
}

function drawBanner(el, b) {
  setBanner(el, b);
  if (b) el.dataset.state = b.key; else delete el.dataset.state;
}

// Two at most, the more urgent one on top; the rest is counted.
function drawBanners(s) {
  const first = stateBanner(s), all = [...(first ? [first] : []), ...notices(s, !!first)];
  const rest = all.length - 2;
  if (rest > 0) all[1].more = t(rest === 1 ? "banner.more_one" : "banner.more_many", { n: rest });
  drawBanner($("banner"), all[0] || null);
  drawBanner($("banner2"), all[1] || null);
}

// --- what happens when --------------------------------------------------------------------
// The past from what the engine recorded, the future as one upper bound plus the order.
function stagesOf(hosts) {
  // The order the engine uses: same stage at the same time, this host last and alone.
  const out = [];
  hosts.forEach((h) => {
    const last = out[out.length - 1];
    if (last && last[0].this_host === h.this_host && last[0].order === h.order) last.push(h); else out.push([h]);
  });
  return out;
}
const boldNames = (list) => `<b>${esc(listText(list))}</b>`;

function overviewSequence(s, byId) {
  const sd = s.shutdown, upses = s.ups || [], hosts = s.hosts || [];
  const past = [], next = [], byTime = {}, done = {};
  upses.filter(onBattery).forEach((u) => {
    const k = batterySince(u);
    (byTime[k] = byTime[k] || []).push(u.name);
  });
  Object.keys(byTime).sort().forEach((k) => past.push({ time: k, tone: "hot", icon: "i-bolt", what: t("course.power_gone"),
    who: boldNames(byTime[k]) }));
  if (sd.triggered) {
    past.push({ time: sd.triggered_at ? fmtTs(sd.triggered_at, "hm") : "", tone: "crit", icon: "i-power", what: t("course.trigger"),
      who: esc(sd.reason || "") });
  }
  hosts.filter((h) => h.shutdown_state !== "idle").forEach((h) => {
    const k = `${h.last_action_at ? fmtTs(h.last_action_at, "hm") : ""}|${h.shutdown_state}|${h.shutdown_state === "failed" ? h.id : ""}`;
    (done[k] = done[k] || []).push(h);
  });
  Object.keys(done).sort().forEach((k) => {
    const [time, state] = k.split("|"), list = done[k], bad = state === "failed";
    past.push({ time, tone: bad ? "crit" : "none", icon: bad ? "i-stop" : "i-server", what: t("course.shutdown"),
      who: boldNames(list.map((h) => h.name)) + (bad && list[0].last_error ? " " + esc(list[0].last_error) : ""),
      right: bad ? toneHtml("crit", "i-stop", t("state.target_failed")) : toneHtml("ok", "i-check", t("state.target_sent")) });
  });

  const waiting = hosts.filter((h) => h.shutdown_state === "idle");
  const off = waiting.filter((h) => h.eligible || targetFate(h, byId).kind === "off");
  const latest = sd.countdown_remaining_s !== null ? sd.countdown_remaining_s : sd.comm_loss_remaining_s;
  if (!sd.triggered && latest !== null) {
    next.push({ next: true, tone: "hot", icon: "i-clock", what: t("course.trigger"), who: latestIn(latest) });
  }
  if (off.length && (latest !== null || sd.triggered || upses.some((u) => u.triggered || onBattery(u)))) {
    stagesOf(off).forEach((st) => next.push({ next: true, tone: "hot", icon: "i-server", what: t("course.shutdown"),
      who: boldNames(targetNames(st)),
      right: st[0].this_host ? esc(t("course.last")) : st.length > 1 ? esc(t("course.together")) : "" }));
  }
  if (!past.length && !next.length) return null;
  const stay = [], na = [];
  waiting.filter((h) => !off.includes(h)).forEach((h) => {
    const f = targetFate(h, byId);
    if (f.kind === "via") stay.push(toneHtml("ok", "i-plug", t("course.not_affected", { target: h.name, ups: listText(f.good.map((u) => u.name)) })));
    else if (!f.kind) na.push(h.name);
  });
  if (na.length) stay.push(toneHtml("none", "i-check", `${listText(na)}: ${t("state.target_unaffected")}`));
  return { html: sequenceHtml([...past, { now: fmtTs(Date.now() / 1000, "hm"), label: t("col.now") }, ...next]), stay: stay.join(""),
    note: s.appliance.dry_run ? t("course.dry_run") : "" };
}

// --- appliance ------------------------------------------------------------------------------
function clusterFacts(c) {
  const bits = [];
  if (!c.quorate) bits.push(t("cluster.noQuorum"));
  if (c.ceph_flags_set && c.ceph_flags_set.length) bits.push(t("cluster.cephFlags", { flags: c.ceph_flags_set.join(", ") }));
  if (c.ha_armed_state && c.ha_armed_state !== "armed") bits.push(t("cluster.haDisarmed", { state: c.ha_armed_state }));
  // Two mistakes that only bite during an outage: the appliance on Ceph storage, and a
  // guest stop that waits for the appliance's own guest to be chosen.
  if (c.self_guest_on_ceph === true) bits.push(t("app.cluster_on_ceph"));
  else if (c.self_guest_missing) bits.push(t("app.cluster_self_unknown"));
  const warn = bits.length;
  if (c.episode_mode === "partial") bits.push(t("cluster.modePartial"));
  else if (c.episode_mode === "full") bits.push(t("cluster.modeFull"));
  const nodes = (c.nodes || []).length;
  const info = [t("app.cluster_nodes", { n: c.nodes_online === nodes ? nodes : `${c.nodes_online}/${nodes}` })];
  if (c.guests_readable) info.push(t("cluster.guests", { running: c.guests_running, total: c.guests_total }));
  if (c.failover && c.sites) {
    info.push(t("cluster.sites", { sites: Object.entries(c.sites).map(([x, n]) => `${x} (${n.join(", ")})`).join(", ") }));
  }
  return { warn, text: [...bits, ...info].join(" · ") };
}

function applianceFacts(s) {
  const a = s.appliance, out = [];
  const add = (name, tone, icon, title, text, link) => out.push(`<div class="t-${tone}" data-fact="${name}">${svgIcon(icon)}<div>${esc(title)}<small>${
    link ? `<a href="${esc(link)}" target="_blank" rel="noopener">${esc(text)}</a>` : esc(text)}</small></div></div>`);
  const tested = (s.hosts || []).filter((h) => h.last_test_at);
  const detail = a.last_selftest_at ? t("app.selftest_detail", { time: fmtTs(a.last_selftest_at, "minute"),
    ok: tested.filter((h) => !h.last_test_error).length, n: tested.length }) : "";
  if (!known(a.last_selftest_ok)) add("selftest", "none", "i-info", t("app.selftest_never"), detail);
  else if (a.last_selftest_ok) add("selftest", "ok", "i-check", t("app.selftest_ok"), detail);
  else add("selftest", "hot", "i-alert", t("app.selftest_failed"), detail);
  (s.clusters || []).forEach((c) => {
    const f = clusterFacts(c), text = { cluster: c.name, n: f.warn };
    add("cluster", f.warn ? "hot" : "ok", f.warn ? "i-alert" : "i-check", !f.warn ? t("app.cluster_ok", text)
      : f.warn === 1 ? t("app.cluster_hint_one", text) : t("app.cluster_hint_many", text), f.text);
  });
  // Notifications never delay a shutdown, but an alarm nobody receives is one nobody acts
  // on, and whoever watches an outage is looking at this page.
  const all = channels(s), dead = deadChannels(s), label = ([, c]) => c.name || c.id;
  if (dead.length) {
    add("notifications", "hot", "i-alert", dead.length === 1 ? t("app.notif_failed_one") : t("app.notif_failed_many", { n: dead.length }),
      dead.map((x) => `${label(x)}: ${x[1].last_delivery_error || "?"}`).join(" · "));
  } else if (all.length) add("notifications", "ok", "i-check", t("app.notif_ok"), all.map(label).join(", "));
  else add("notifications", "none", "i-info", t("app.notif_none"), "");
  const days = Math.floor(a.uptime_s / 86400);
  add("uptime", "none", "i-clock", days > 1 ? t("app.uptime_many", { n: days }) : days ? t("app.uptime_one")
    : t("app.uptime_today", { time: fmtUptime(a.uptime_s) }), fmtTs(Date.now() / 1000 - a.uptime_s, "minute"));
  if (a.update_available) {
    add("update", "info", "i-sync", t("app.update", { version: a.update_available }), t("app.update_open"), releaseUrl(a.update_available));
  }
  return out.join("");
}

// --- drawing ----------------------------------------------------------------------------------
let ovSupply = null;

const policyWord = (feeds, policy) => feeds.length > 1 ? t(policy === "any" ? "hosts.policyOr" : "hosts.policyAnd") : "";

function renderOverview(s) {
  const upses = s.ups || [], hosts = s.hosts || [];
  const byId = Object.fromEntries(upses.map((u) => [u.id, u]));
  drawBanners(s);

  // Without a UPS or without a target there is nothing to draw, but something to do.
  const box = $("ovEmpty");
  const missing = [];
  if (!upses.length) missing.push(["ups", t("banner.no_ups.title"), t("banner.no_ups.text"), t("btn.add_ups")]);
  if (!hosts.length) missing.push(["target", t("banner.no_target.title"), t("banner.no_target.text"), t("btn.add_target")]);
  box.hidden = !missing.length;
  setHtml(box, missing.map(([, title, text, add]) =>
    `<div class="empty-box"><span><b>${esc(title)}</b><br>${esc(text)}</span>${btnHtml("", "i-plus", add)}</div>`).join(""));
  box.querySelectorAll("button").forEach((b, i) => { b.onclick = () => openSettings(missing[i][0]); });
  $("ovSupply").hidden = !upses.length;
  if (upses.length) {
    ovSupply = ovSupply || new Supply($("ovSupply"));
    ovSupply.update({
      ups: upses.map((u) => ({ id: u.id, name: u.name, ...upsLook(u), vals: u.incomplete ? "" : upsValues(u), foot: upsFoot(u),
        pop: (win) => upsPop(win, u.id) })),
      targets: hosts.map((h) => {
        const f = targetFate(h, byId), feeds = (h.feeds || []).map((x) => x.id);
        return { id: h.id, name: h.name + (h.this_host ? " ★" : ""), icon: TYPE_ICONS[h.type] || "i-server",
          sub: [hostTypeLabel(h.type), h.cluster ? h.cluster_name || t("sec.cluster") : "", h.site].filter(Boolean).join(" · "),
          policy: policyWord(feeds, h.ups_policy), feeds,
          half: f.kind === "via" ? feeds.filter((id) => byId[id] && (onBattery(byId[id]) || byId[id].triggered)) : [],
          state: targetState(h, byId, s), pop: (win) => targetPop(win, h.id) };
      }),
    });
  }
  const seq = overviewSequence(s, byId);
  $("ovSeqPanel").hidden = !seq;
  if (seq) {
    setHtml($("ovSeq"), seq.html);
    setHtml($("ovStay"), seq.stay);
    $("ovStay").hidden = !seq.stay;
    $("ovSeqNote").textContent = seq.note;
    $("ovSeqNote").hidden = !seq.note;
  }
  setHtml($("ovFacts"), applianceFacts(s));
  // Offered while there is something to undo, never during a shutdown: undoing the
  // preparation there would arm HA while the nodes are powering off.
  $("restoreClusterBtn").hidden = !(s.clusters || []).some((c) => c.needs_recovery) || !!s.shutdown.triggered;
  refreshPop();
}

// The header says on every page whether the appliance would act and whether it is busy.
function renderHeaderState(s) {
  const dry = s.appliance.dry_run, mode = $("navMode");
  mode.hidden = false;
  mode.classList.toggle("dry", dry);
  mode.dataset.tip = t(dry ? "tip.mode_dry_run" : "tip.mode_armed");
  $("navModeUse").setAttribute("href", dry ? "#i-flask" : "#i-shield");
  $("navModeText").textContent = t(dry ? "mode.dry_run" : "mode.armed_label");
  const b = stateBanner(s, false);
  $("navStatus").hidden = !b;
  if (!b) return;
  $("navStatus").dataset.state = b.key;
  $("navStatusUse").setAttribute("href", "#" + b.icon);
  $("navStatusText").textContent = t(b.key === "triggered" ? "login.status_triggered"
    : b.key === "battery" ? "state.ups_battery" : "state.ups_unreachable");
}
