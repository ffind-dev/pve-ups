"use strict";
// Session, header, API access and the settings form. The overview is drawn by overview.js,
// the list of settings pages, the save bar and the checks before saving are in settings.js.

const SECRET_PLACEHOLDER = "**********";

// --- theme (light / dark / auto), persisted client-side, offline -------------
const THEMES = ["auto", "light", "dark"];
const THEME_ICONS = { auto: "i-auto", light: "i-sun", dark: "i-moon" };
function applyTheme(mode) {
  document.documentElement.setAttribute("data-theme", mode);
  $("themeUse").setAttribute("href", "#" + THEME_ICONS[mode]);
  $("themeBtn").setAttribute("aria-label", t("theme." + mode));
  $("themeBtn").dataset.tip = t("theme." + mode);
}
(function initTheme() {
  const saved = localStorage.getItem("pve-usv-theme");
  applyTheme(THEMES.includes(saved) ? saved : "auto");
  $("themeBtn").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme") || "auto";
    const next = THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length];
    localStorage.setItem("pve-usv-theme", next);
    applyTheme(next);
    if (tipFor === $("themeBtn")) showTip($("themeBtn"));
  };
})();

// --- time display (#55) -------------------------------------------------------
// One unambiguous format everywhere — ISO date, 24-hour clock — in the APPLIANCE's time
// zone, never the browser's locale or zone. "04/12" means two different days on two
// continents, and the event log, the history and the webhooks have to agree on what
// "08:29" was. The zone comes with every /api/status (appliance.timezone); until the first
// one arrives, or when the system names none, the browser's own zone is used, shifted to
// the appliance's reported UTC offset where that is known.
let applianceTz = "";        // IANA name, validated; "" = not known
let applianceOffsetS = null; // current UTC offset of the appliance, fallback only
const _tzFormatters = {};

function setApplianceZone(tz, offsetS) {
  if (typeof offsetS === "number") applianceOffsetS = offsetS;
  if (!tz || tz === applianceTz) return;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: tz });
    applianceTz = tz;
  } catch (_) { /* unknown to this browser: keep the offset fallback */ }
}

// Wall-clock parts of an instant in the appliance's zone. Accepts epoch seconds, an ISO
// string or a Date.
function tsParts(input) {
  const d = input instanceof Date ? input
    : typeof input === "number" ? new Date(input * 1000) : new Date(input);
  if (!Number.isFinite(d.getTime())) return null;
  if (applianceTz) {
    let f = _tzFormatters[applianceTz];
    if (!f) {
      f = _tzFormatters[applianceTz] = new Intl.DateTimeFormat("en-US", {
        timeZone: applianceTz, hourCycle: "h23", year: "numeric", month: "2-digit",
        day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
      });
    }
    const p = {};
    for (const { type, value } of f.formatToParts(d)) p[type] = value;
    return { y: +p.year, mo: +p.month, d: +p.day, h: +p.hour % 24, mi: +p.minute, s: +p.second };
  }
  if (applianceOffsetS !== null) {
    const u = new Date(d.getTime() + applianceOffsetS * 1000);
    return { y: u.getUTCFullYear(), mo: u.getUTCMonth() + 1, d: u.getUTCDate(),
             h: u.getUTCHours(), mi: u.getUTCMinutes(), s: u.getUTCSeconds() };
  }
  return { y: d.getFullYear(), mo: d.getMonth() + 1, d: d.getDate(),
           h: d.getHours(), mi: d.getMinutes(), s: d.getSeconds() };
}

// mode: "datetime" 2026-12-04 08:29:13 · "minute" 2026-12-04 08:29 · "date" 2026-12-04 ·
// "time" 08:29:13 · "hm" 08:29 · "short" 12-04 08:29 · "day" 12-04
function fmtTs(input, mode = "datetime") {
  const p = tsParts(input);
  if (!p) return "–";
  const z = (n) => String(n).padStart(2, "0");
  const date = `${p.y}-${z(p.mo)}-${z(p.d)}`, hm = `${z(p.h)}:${z(p.mi)}`;
  switch (mode) {
    case "minute": return `${date} ${hm}`;
    case "date": return date;
    case "time": return `${hm}:${z(p.s)}`;
    case "hm": return hm;
    case "short": return `${z(p.mo)}-${z(p.d)} ${hm}`;
    case "day": return `${z(p.mo)}-${z(p.d)}`;
    default: return `${date} ${hm}:${z(p.s)}`;
  }
}

// Offset of the appliance's zone from UTC at a given instant (epoch seconds), so day
// ticks and the From/To fields follow the appliance's midnight, DST included.
function tzOffsetAt(ts) {
  const p = tsParts(ts);
  if (!p) return 0;
  return Math.round((Date.UTC(p.y, p.mo - 1, p.d, p.h, p.mi, p.s) / 1000) - Math.floor(ts));
}

async function api(path, method = "GET", body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) {
    const msg = (data && data.detail) ? data.detail : `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data;
}

const VIEWS = ["login", "firstrun", "dashboard", "history", "simulation", "settings"];
function show(view) {
  closePop();
  hideTip();
  VIEWS.forEach((v) => { $(v).hidden = (v !== view); });
  document.querySelectorAll("#mainNav .tab").forEach((tab) => {
    const on = tab.dataset.view === view;
    tab.classList.toggle("active", on);
    if (on) tab.setAttribute("aria-current", "page"); else tab.removeAttribute("aria-current");
  });
  const signedOut = view === "login" || view === "firstrun";
  document.body.classList.toggle("signed-out", signedOut);
  $("topbar").hidden = signedOut;
  $("saveBar").hidden = view !== "settings";
  // history.js and simulate.js stop their refresh when their tab is left.
  if (view !== "history") leaveHistory();
  if (view !== "simulation") leaveSimulation();
}

// --- bootstrap --------------------------------------------------------------
let pollTimer = null;
let deployment = "lxc";  // "lxc" (default) or "docker" - set from /api/session in boot()
// Version this page was loaded with. A different one in /api/status means the service
// restarted into an update underneath us, so this app.js no longer matches the backend.
let bootVersion = null;

async function boot() {
  const s = await api("/api/session");
  deployment = s.deployment || "lxc";
  if (s.password_set && s.authenticated) { enterApp(); return; }
  if (pollTimer) clearInterval(pollTimer);
  const view = s.password_set ? "login" : "firstrun";
  show(view);
  $(view === "login" ? "loginPw" : "newPw").focus();
  if (view === "login") {
    refreshSignIn();
    pollTimer = setInterval(refreshSignIn, 3000);
  }
}

// Whoever opens this page during an outage should not have to sign in to learn about it.
// /api/status is public; when it does not answer, the form simply stays as it is.
async function refreshSignIn() {
  let s;
  try { s = await api("/api/status"); } catch (_) {
    drawBanner($("loginBanner"), { key: "offline", tone: "none", icon: "i-nolink", title: t("login.offline") });
    return;
  }
  if ($("login").hidden) return;
  setApplianceZone(s.appliance.timezone, s.appliance.utc_offset_s);
  $("version").textContent = "PVE-UPS " + s.appliance.version;
  const b = stateBanner(s, false), ready = targetsReady(s);
  drawBanner($("loginBanner"), b || (s.ups.length ? { key: "mains", tone: "ok", icon: "i-plug", html: esc(ready),
    title: s.ups.length === 1 ? t("login.status_mains_one", { ups: s.ups[0].name }) : t("login.status_mains") }
    : { key: "none", tone: "none", icon: "i-info", title: t("login.status_none") }));
}

// Only what the self-test has established: before the first one, nothing is claimed.
function targetsReady(s) {
  const tested = (s.hosts || []).filter((h) => h.last_test_at), n = tested.length;
  const ok = tested.filter((h) => !h.last_test_error && !h.incomplete).length;
  if (!n) return "";
  if (n === 1) return t(ok ? "targets.ready_one" : "targets.not_ready_one");
  return t("targets.ready", { ok, n });
}

function enterApp() {
  show("dashboard");
  applyDeploymentMode();
  startDashboard();
}

// In Docker deployments there is no privileged agent, so the NTP/timezone fields and
// the in-app update uploader have no effect - hide them and show guidance instead.
function applyDeploymentMode() {
  if (deployment !== "docker") return;
  $("sysTimeRow").hidden = true;
  $("sysDockerNote").hidden = false;
  $("updBtnRow").hidden = true;
  $("updDiagWrap").hidden = true;
  $("updDockerNote").hidden = false;
}

// --- auth -------------------------------------------------------------------
// Both of these are <form onsubmit> rather than <button onclick>, and that is what makes
// password managers offer to fill and to save (see index.html). It also covers the Enter
// key for free, which used to need a keydown listener of its own.
function formError(id, text) { say($(id), "bad", text); }

$("firstrunForm").onsubmit = async (e) => {
  e.preventDefault();
  const pw = $("newPw").value;
  // The rule itself lives in the backend; said here before anything is sent.
  if (pw.length < 6) { formError("firstErr", t("err.pw_short")); $("newPw").focus(); return; }
  if (pw !== $("newPw2").value) { formError("firstErr", t("err.pw_differs")); $("newPw2").focus(); return; }
  try {
    await api("/api/password", "POST", { new_password: pw });
    location.reload();
  } catch (err) { formError("firstErr", err.message); }
};

$("loginForm").onsubmit = async (e) => {
  e.preventDefault();
  formError("loginErr", "");
  try {
    await api("/api/login", "POST", { password: $("loginPw").value });
    $("loginPw").value = "";
    enterApp();
  } catch (err) {
    formError("loginErr", err.message === "Wrong password" ? t("login.wrong_pw") : err.message);
    $("loginPw").select();
  }
};

document.querySelectorAll(".pw-eye").forEach((btn) => {
  const input = btn.parentElement.querySelector("input");
  const draw = () => {
    btn.setAttribute("aria-label", t(input.type === "password" ? "login.show_pw" : "login.hide_pw"));
    btn.setAttribute("aria-pressed", String(input.type !== "password"));
  };
  btn.onclick = () => { input.type = input.type === "password" ? "text" : "password"; draw(); input.focus(); };
  // Sent as a password again, so the browser never offers it as ordinary text later.
  input.form.addEventListener("submit", () => { input.type = "password"; draw(); });
  draw();
});

$("logoutBtn").onclick = async () => {
  if (settingsDirty() && !confirm(t("savebar.confirm_discard"))) return;
  await api("/api/logout", "POST");
  forgetChanges();
  location.reload();
};

// --- tabs -------------------------------------------------------------------
async function openView(v) {
  // Guarded: /api/config needs a session while /api/status does not, so an expired
  // cookie used to make "Settings" do nothing at all — loadConfig() rejected, show()
  // never ran, and the dashboard kept ticking as if everything were fine.
  if (v === "settings" && !settingsDirty()) {
    // With unsaved changes the form stays as it was left; saving compares it with the
    // stored configuration (see saveConfig).
    try { await loadConfig(); } catch (e) {
      await boot();          // most likely the session expired: back to the login
      return;
    }
  }
  show(v);
  if (v === "settings") showPage();
  if (v === "history") await enterHistory();
}
document.querySelectorAll("#mainNav .tab").forEach((tab) => { tab.onclick = () => openView(tab.dataset.view); });
$("homeBtn").onclick = () => openView("dashboard");

async function openHistoryFor(id) {
  await openView("history");
  chooseHistoryUps(id);
}

// --- dashboard --------------------------------------------------------------
function startDashboard() {
  refreshStatus();
  refreshEvents();
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(() => { refreshStatus(); refreshEvents(); }, 3000);
}

// Short label for tight spots (target column, list of targets) — "Proxmox BS" instead
// of the full product name, so a PBS row is no wider than a PVE one. The type dropdown
// keeps the spelled-out name, where being unambiguous matters more than width.
// HOST_TYPES is declared further down (with the other config tables); a config written
// before the type existed reports none, which reads as the only target type back then.
function hostTypeLabel(ty) {
  const known = HOST_TYPES.some(([v]) => v === ty);
  return known ? t("htype." + ty + "Short") : (ty || t("htype.pveShort"));
}

// Seconds -> "1 d 3 h 20 min" (compact, readable uptime).
function fmtUptime(s) {
  if (s === null || s === undefined) return "–";
  s = Math.floor(s);
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  const parts = [];
  if (d) parts.push(d + " d");
  if (h || d) parts.push(h + " h");
  parts.push(m + " min");
  return parts.join(" ");
}

// An update restarts the service while open tabs keep running the old app.js against
// the new backend. Ask for a reload instead of letting the mismatch play out silently;
// the reload is enough because "/" is never cached and the assets carry fresh stamps.
function checkAppVersion(version) {
  if (!version) return;
  if (bootVersion === null) { bootVersion = version; return; }
  if (version === bootVersion || !$("reloadNote").hidden) return;
  setBanner($("reloadNote"), { tone: "info", icon: "i-sync", title: t("banner.new_version.title", { version }), html: esc(t("banner.new_version.text")),
    action: { label: t("btn.reload"), run: () => location.reload() } });
}

// A newer release, if somebody asked for the check (app/release_check.py). Only a link:
// downloading and uploading stay with the reader.
const releaseUrl = (version) => "https://github.com/ffind-dev/pve-ups/releases/tag/v" + encodeURIComponent(version);

function drawUpdateNote(version) {
  const el = $("updateNote");
  el.hidden = !version;
  if (!version) return;
  el.href = releaseUrl(version);
  setHtml(el, svgIcon("i-sync") + esc(t("app.update", { version })));
}

// Last snapshot, kept so the settings view can show things only /api/status knows —
// currently how each webhook's last delivery went.
let lastStatus = null;

async function refreshStatus() {
  let s;
  try { s = await api("/api/status"); } catch (_) { return; }
  lastStatus = s;
  setApplianceZone(s.appliance.timezone, s.appliance.utc_offset_s);
  simSync();
  updateDelivery();
  $("version").textContent = "PVE-UPS " + s.appliance.version;
  drawUpdateNote(s.appliance.update_available);
  // The tab exists only while the history is recorded; switched off elsewhere (another
  // browser, a backup import), an open History view falls back to the dashboard.
  const histOn = !!s.appliance.history_enabled;
  $("historyTab").hidden = !histOn;
  if (!histOn && !$("history").hidden) show("dashboard");
  checkAppVersion(s.appliance.version);
  renderHeaderState(s);
  renderOverview(s);
  rememberClusterNames(s.hosts);
  if (!$("settings").hidden) renderNav();
}

// The event log card: 50 newest entries, or — while a filter is typed — the newest 50
// matches among the last 500. The filter matches the fixed event code (as a prefix, so
// "32" finds every site-failover event), the text, and the structured parameters (UPS,
// host and cluster ids), which is what makes "everything about UPS-A" a one-word search.
let lastEvents = [];

function eventMatches(e, q) {
  if (!q) return true;
  if (e.code != null && String(e.code).startsWith(q)) return true;
  const hay = [e.event, e.detail, ...Object.values(e.params || {})].join(" ").toLowerCase();
  return q.toLowerCase().split(/\s+/).every((w) => hay.includes(w));
}

const SEVERITIES = { info: ["none", "i-info"], warning: ["hot", "i-alert"], critical: ["crit", "i-stop"] };
function severityHtml(sev) {
  const [tone, icon] = SEVERITIES[sev] || SEVERITIES.info;
  return toneHtml(tone, icon, SEVERITIES[sev] ? t("sev." + sev) : sev);
}

function renderEvents() {
  const q = $("evFilter").value.trim();
  const shown = lastEvents.filter((e) => eventMatches(e, q)).slice(0, 50);
  const manual = "/" + t("manual.file");
  // esc() everywhere: event details carry device-/network-supplied strings (SNMP error
  // texts, Proxmox responses) — never trust them as HTML.
  setHtml($("d_events"), shown.map((e) =>
    `<tr><td class="nowrap">${fmtTs(e.ts)}</td><td class="nowrap">${severityHtml(e.severity)}</td>
      <td data-l="${esc(t("col.code"))}">${e.code != null
        ? `<a class="ev-code" href="${manual}#ev-${Number(e.code)}" target="_blank" rel="noopener"
             data-tip="${esc(t("tip.event_code"))}">${Number(e.code)}</a>`
        : "–"}</td>
      <td>${esc(e.event)}</td><td class="muted">${esc(e.detail || "")}</td></tr>`).join("")
    || `<tr><td class="empty" colspan="5">${esc(t(q ? "events.noMatch" : "events.none"))}</td></tr>`);
}

// Every request is numbered and only the newest reply is drawn: the 3-s poll fetches 50
// rows, the filter 500, and a slower older reply must not replace a newer one.
let eventsReq = 0;
async function refreshEvents() {
  let ev;
  const filtering = $("evFilter").value.trim();
  const mine = ++eventsReq;
  try { ev = await api(`/api/events?limit=${filtering ? 500 : 50}`); } catch (_) { return; }
  if (mine !== eventsReq) return;
  lastEvents = Array.isArray(ev) ? ev : [];
  renderEvents();
}

// Filter what is shown at once, and fetch the longer list once typing pauses.
let evFilterTimer = null;
$("evFilter").addEventListener("input", () => {
  renderEvents();
  clearTimeout(evFilterTimer);
  evFilterTimer = setTimeout(refreshEvents, 250);
});

// Runs one action of the overview and says next to the buttons how it went.
async function runAction(busy, call) {
  const out = $("actionMsg");
  say(out, "busy", busy);
  try {
    const r = await call();
    say(out, r.ok === false ? "bad" : "ok", r.message);
  } catch (e) { say(out, "bad", e.message); }
  refreshStatus();
  refreshEvents();
}

$("testShutdownBtn").onclick = () => {
  if (confirm(t("confirm.testShutdown"))) runAction(t("msg.testing"), () => api("/api/test/shutdown", "POST"));
};
$("resetBtn").onclick = () => runAction(t("msg.testing"), async () => {
  await api("/api/reset", "POST");
  return { message: t("msg.reset") };
});
$("selftestBtn").onclick = () => runAction(t("msg.selftesting"), () => api("/api/selftest/run", "POST"));
$("restoreClusterBtn").onclick = () => {
  if (confirm(t("confirm.restoreCluster"))) runAction(t("msg.restoringCluster"), () => api("/api/cluster/restore", "POST"));
};
$("clearLogBtn").onclick = async () => {
  if (!confirm(t("confirm.clear_log"))) return;
  try { await api("/api/events", "DELETE"); } catch (e) { say($("actionMsg"), "bad", e.message); }
  refreshEvents();
};

// Cluster name per host, keyed by the host id (HostConfig.key on the backend). It is
// discovered from the API, not configured, so the settings cards can only learn it from a
// status refresh — hence this cache and the redraw below. Keyed on the id rather than the
// node name so that correcting a name does not orphan the entry.
const CLUSTER_NAMES = {};

function rememberClusterNames(hosts) {
  let changed = false;
  (hosts || []).forEach((h) => {
    if (!h.cluster_name || !h.id) return;
    if (CLUSTER_NAMES[h.id] !== h.cluster_name) {
      CLUSTER_NAMES[h.id] = h.cluster_name;
      changed = true;
    }
  });
  // Only on a real change: the summary is rewritten on every keystroke otherwise.
  if (changed) {
    document.querySelectorAll("#hostRows .host-cfg").forEach((el) => {
      if (el._updSum) el._updSum();
    });
  }
}

// --- settings ---------------------------------------------------------------
let currentConfig = null;

function setVal(id, v) { const el = $(id); if (el) el.value = (v === null || v === undefined) ? "" : v; }
function setChk(id, v) { const el = $(id); if (el) el.checked = !!v; }
function getVal(id) { return $(id).value; }
function getNum(id) { const v = $(id).value.trim(); return v === "" ? null : Number(v); }
function getChk(id) { return $(id).checked; }

// ===== UPS devices (dynamic list) ==========================================
// t() is available at parse time (i18n.js loads before app.js).
const AUTH_PROTOS = [["none", t("proto.none")], ["md5", "MD5"], ["sha", "SHA"], ["sha256", "SHA-256"], ["sha512", "SHA-512"]];
const PRIV_PROTOS = [["none", t("proto.none")], ["des", "DES"], ["aes", "AES-128"], ["aes256", "AES-256"]];
// Must match config.UpsSourceType; tests/test_i18n.py keeps the labels in both dictionaries.
const SOURCE_TYPES = [["snmp", t("src.snmp")], ["nut", t("src.nut")], ["apcupsd", t("src.apcupsd")]];
// Must match config.SnmpMib; tests/test_i18n.py keeps the labels in both dictionaries.
const SNMP_MIBS = [["auto", t("mib.auto")], ["rfc1628", t("mib.rfc1628")], ["apc", t("mib.apc")],
  ["cyberpower", t("mib.cyberpower")]];
const DEFAULT_PORTS = { snmp: 161, nut: 3493, apcupsd: 3551 };
// Must match config.HostType; tests/test_i18n.py keeps the labels in both dictionaries.
const HOST_TYPES = [["pve", t("htype.pve")], ["pbs", t("htype.pbs")], ["ssh", t("htype.ssh")]];
// API targets only: the port the URL is switched to when the type changes. SSH has no URL.
const HOST_DEFAULT_PORTS = { pve: 8006, pbs: 8007 };
// The command each SSH preset runs — the same table as config.SSH_COMMAND_PRESETS
// (tests/test_ssh.py keeps them equal). "custom" runs the card's own command.
const SSH_PRESETS = {
  systemd: "systemctl poweroff",
  poweroff: "poweroff",
  shutdown: "shutdown -h now",
  windows: "shutdown /s /t 0",
};
// Hard power-offs rather than shutdowns: the form warns while typing. The same list as
// config.SSH_HARD_PATTERNS (tests/test_ssh.py), so the backend and the form agree.
const SSH_HARD_PATTERNS = [
  /\b(?:poweroff|halt|reboot|shutdown)\b[^;&|]*\s(?:-f|-ff|--force)\b/i,
  /\bsystemctl\b[^;&|]*\s(?:-f|-ff|--force)\b/i,
  /sysrq/i,
  /\bipmitool\b[^;&|]*\bpower\s+(?:off|reset|cycle)\b/i,
];
// What SshHostConfig.remote_command sends, for the authorized_keys line and the preview.
function sshRemoteCommand(preset, own, sudo) {
  const base = preset === "custom" ? own.trim() : (SSH_PRESETS[preset] || "");
  if (!base) return "";
  if (sudo === "nopasswd") return "sudo -n " + base;
  if (sudo === "password") return "sudo -S -p '' " + base;
  return base;
}
// UPS power-off (#45): the allowlist, nothing else is offered.
const POWER_OFF_CMDS = [["shutdown.return", "shutdown.return"]];
// Order and values mirror config.WebhookFormat / WebhookLevel (tests/test_i18n.py checks it).
const WEBHOOK_FORMATS = [["json", t("whfmt.json")], ["teams", t("whfmt.teams")], ["text", t("whfmt.text")], ["slack", t("whfmt.slack")], ["discord", t("whfmt.discord")], ["ntfy", t("whfmt.ntfy")], ["custom", t("whfmt.custom")]];
const WEBHOOK_LEVELS = [["info", t("opt.sev_info")], ["warning", t("opt.sev_warning")], ["critical", t("opt.sev_critical")]];
const opts = (list, val) => list.map(([v, l]) => `<option value="${v}" ${v === val ? "selected" : ""}>${l}</option>`).join("");
const triVal = (v) => v === true ? "on" : v === false ? "off" : "";

// A fresh id for a card the user just added — never one the backend still holds a secret
// for.
//
// Reading the lowest free "upsN"/"hostN" off the FORM alone was the wrong half of the
// answer: delete host2, add a host, and the new card is handed host2 again. The backend
// then matches that id against the STORED host2 and copies its API token into the new
// entry (an empty secret field means "unchanged"), so a brand-new shutdown target arrives
// pre-loaded with a different machine's credentials, pointed at a different IP.
//
// So the last loaded configuration is consulted as well — it still lists the entry that
// was just removed from the form, which is exactly the one that must not be handed out
// again. Once the deletion has been saved, loadConfig() refreshes it and the number is
// genuinely free: there is no stored secret left for _reconcile_secret() to resolve the
// placeholder to, so it resolves to "".
//
// Deliberately not a random suffix, which was the first fix here and solved it by making
// the id unreadable: an entry without a name falls back to its id (UpsBase.label,
// WebhookConfig.label), so the dashboard, the topology, the feed checkboxes, the event log
// and every webhook message would have called it "ups-a3f9k2".
//
// What this does NOT cover, and a random suffix would have: a second browser tab whose
// configuration predates an entry another tab added and saved. That tab sees the number as
// free on both counts and can hand it out again. It is a narrow case and already a losing
// one — a whole-config POST from a stale tab overwrites the other tab's work regardless —
// and for the entry where it would matter most it is closed anyway: incompleteCards()
// refuses to save a host card whose id the loaded configuration does not know without a
// token secret typed into it, so nothing is left for the backend to fill in.
//
// assign_*_ids() on the backend leaves a non-empty id alone either way, so whatever is
// picked here survives the round trip unchanged.
function newCardId(prefix, selector, stored) {
  const taken = new Set(Array.from(document.querySelectorAll(selector)).map((el) => el.value));
  (stored || []).forEach((entry) => { if (entry && entry.id) taken.add(entry.id); });
  let n = 1;
  while (taken.has(prefix + n)) n += 1;
  return prefix + n;
}

function nextUpsId() {
  return newCardId("ups", "#upsList .u_id", currentConfig && currentConfig.ups);
}

function upsMeta() {
  return Array.from(document.querySelectorAll("#upsList .ups-cfg")).map((d) => ({
    id: d.querySelector(".u_id").value,
    name: d.querySelector(".u_name").value.trim() || d.querySelector(".u_id").value,
  }));
}

// ===== parts of an entry page ==============================================
// The sentence beside a field is hint.<class>, or hint.<class>.<variant> where it depends
// on the type or on the chosen value; setHint() swaps it. The label is lbl.<class> unless
// another key is given.
function hintText(name, variant) {
  if (!name) return "";
  const special = `hint.${name}.${variant}`, plain = `hint.${name}`;
  if (variant && I18N.en[special] !== undefined) return t(special);
  return I18N.en[plain] === undefined ? "" : t(plain);
}
function setHint(row, name, variant) {
  const text = hintText(name, variant), h = row.querySelector(":scope > .hint");
  h.hidden = !text;
  h.querySelector(".hint-t").textContent = text;
}
// Every hint of an entry that has a text for this type.
function setHints(entry, type) {
  entry.querySelectorAll(".field[data-hint]").forEach((row) => {
    if (I18N.en[`hint.${row.dataset.hint}.${type}`] !== undefined) setHint(row, row.dataset.hint, type);
  });
}

const attrs = (o) => Object.entries(o).filter(([, v]) => v !== null && v !== undefined && v !== false)
  .map(([k, v]) => v === true ? ` ${k}` : ` ${k}="${esc(v)}"`).join("");
const inp = (cls, value, size = "mid", more = {}) =>
  `<input class="${cls} ${size}"${attrs({ value: value ?? "", ...(size === "num" ? { type: "number" } : {}), ...more })} />`;
// autocomplete="new-password": the sign-in form has a user name field so that password
// managers recognise it, which makes every other password box on the site a candidate.
// The UI password silently pasted over an API token would be discovered during an outage.
// "new-password" is the value managers honour here; "off" is widely ignored.
const secret = (cls, stored) => inp(cls, "", "mid",
  { type: "password", autocomplete: "new-password", placeholder: stored === SECRET_PLACEHOLDER ? t("cfg.unchanged") : "" });
const chk = (cls, on, more = {}) => `<input class="${cls}" type="checkbox"${attrs({ checked: !!on, ...more })} />`;
const sel = (cls, list, value) => `<select class="${cls} mid">${opts(list, value)}</select>`;
const fld = (cls, ctl, o = {}) => fieldHtml({ ...o, ctl, label: t(o.label || "lbl." + cls),
  hintName: o.hint || cls, hint: hintText(o.hint || cls, o.variant) });
const btnHtml = (cls, icon, text, kind = "") =>
  `<button type="button" class="btn${kind ? " " + kind : ""} ${cls}">${icon ? svgIcon(icon) : ""}<span>${esc(text)}</span></button>`;
const docLink = (anchor, text = t("msg.more_in_manual"), cls = "") =>
  `<a${cls ? ` class="${cls}"` : ""} data-manual="${anchor}" target="_blank" rel="noopener">${esc(text)}</a>`;
// Below a control: a plain remark, or one with a tone. ``cls`` keeps it addressable.
const under = (html, cls = "", hidden = false) => `<p class="under${cls ? " " + cls : ""}"${hidden ? " hidden" : ""}>${html}</p>`;
const remark = (tone, html, cls = "", hidden = false) => `<p class="fmsg t-${tone}${cls ? " " + cls : ""}"${hidden ? " hidden" : ""}>${
  svgIcon(tone === "info" ? "i-info" : "i-alert")}<span>${html}</span></p>`;

// Head of an entry page: symbol and name, what it is, test and remove. ``p`` is the
// prefix of its classes (u, h, w, m).
function entryHead(p, id, test, diag) {
  return `<input type="hidden" class="${p}_id" value="${esc(id)}" />
    <div class="entry-head"><h1><span class="e-icon"></span><span class="${p}_sum_name"></span></h1><span class="muted ${p}_sum_sub"></span>
      <div class="row push">${btnHtml(p + "_test", p === "w" || p === "m" ? "i-send" : "i-pulse", test)}${
        btnHtml(p + "_del", "i-trash", t("btn.remove"), "quiet")}</div></div>
    <p class="result ${p}_msg" role="status" hidden></p>${diag ? `
    <details class="diag ${p}_diagwrap" hidden><summary>${esc(t("lbl.diagnosis"))}</summary><pre class="${p}_diag"></pre></details>` : ""}`;
}

function entryElement(page, cls) {
  const div = document.createElement("div");
  div.className = "entry " + cls;
  div.dataset.page = page;
  div.hidden = true;
  return div;
}

// Entries already on disk hold credentials that go with them; a draft is just dropped.
function removeEntry(div, group, name, stored) {
  if (stored && !confirm(t("confirm.remove", { name }))) return false;
  div.remove();
  formChanged();
  showPage(group);
  return true;
}
const isStored = (list, id) => (list || []).some((x) => x.id === id);

// What a test answered, with the time. It steps back as soon as the entry is edited,
// because it no longer describes what is in the form (see settings.js).
function sayTested(el, ok, text, when = "res.checked_at") {
  say(el, ok ? "ok" : "bad", text);
  const span = document.createElement("span");
  span.className = "muted when";
  span.textContent = t(when, { time: fmtTs(Date.now() / 1000, "hm") });
  el.append(span);
}

// Diagnostics below a result: open on its own exactly when there is something to see.
function showDiag(wrap, text, trouble) {
  wrap.querySelector("pre").textContent = text;
  wrap.hidden = false;
  wrap.open = trouble;
}

function renderUps(list) {
  $("upsList").replaceChildren();
  list.forEach((u) => addUpsCard(u));
}

function addUpsCard(u) {
  u = u || {};
  const ov = u.overrides || {};
  const po = u.power_off || {};
  const id = u.id || nextUpsId();
  const type = u.type || "snmp";
  const div = entryElement("ups:" + id, "ups-cfg");
  div.innerHTML = entryHead("u", id, t("btn.test"), true)
    + sectionHtml("i-link", t("sec.connection"),
      fld("u_name", inp("u_name", u.name, "mid", { placeholder: t("cfg.upsNamePh", { id }) }), { label: "cfg.name" })
      + fld("u_type", sel("u_type", SOURCE_TYPES, type), { label: "cfg.srcType", variant: type,
        under: remark("hot", esc(t("warn.type_change")), "typechange", true) })
      + fld("u_host", inp("u_host", u.host, "mid", { placeholder: "10.0.0.9" }), { label: "cfg.hostip", variant: type })
      + fld("u_port", inp("u_port", u.port || DEFAULT_PORTS[type], "num"), { label: "cfg.port", variant: type })
      + fld("u_version", sel("u_version", [["v1", "v1"], ["v2c", "v2c"], ["v3", "v3"]], u.version || "v2c"), { label: "cfg.version", row: "for-snmp" })
      + fld("u_community", inp("u_community", "", "mid", { autocomplete: "off",
        placeholder: u.community === SECRET_PLACEHOLDER ? t("cfg.unchanged") : "public" }), { label: "cfg.community", row: "for-v2c" })
      + fld("u_mib", sel("u_mib", SNMP_MIBS, u.mib || "auto"), { label: "cfg.mib", row: "for-snmp" })
      + fld("u_ups_name", inp("u_ups_name", u.ups_name, "mid", { placeholder: "ups" }), { label: "cfg.nutName", row: "for-nut" })
      + fld("u_nut_user", inp("u_nut_user", u.username, "mid", { autocomplete: "off" }), { label: "cfg.nutUser", row: "for-nut" })
      + fld("u_nut_pass", secret("u_nut_pass", u.password), { label: "cfg.nutPw", hint: "secret", row: "for-nut" })
      + noteHtml("hot", esc(t("warn.apcupsd_thresholds")) + " " + docLink("apcupsd"), "for-apcupsd"))
    + sectionHtml("i-key", t("sec.v3"),
      fld("u_v3_user", inp("u_v3_user", u.v3_user, "mid", { autocomplete: "off" }), { label: "cfg.v3user" })
      + fld("u_v3_auth_proto", sel("u_v3_auth_proto", AUTH_PROTOS, u.v3_auth_proto || "sha"), { label: "cfg.v3auth" })
      + fld("u_v3_auth_pass", secret("u_v3_auth_pass", u.v3_auth_pass), { label: "cfg.v3authpw", hint: "secret" })
      + fld("u_v3_priv_proto", sel("u_v3_priv_proto", PRIV_PROTOS, u.v3_priv_proto || "aes"), { label: "cfg.v3priv" })
      + fld("u_v3_priv_pass", secret("u_v3_priv_pass", u.v3_priv_pass), { label: "cfg.v3privpw", hint: "secret" }), { cls: "for-v3" })
    + sectionHtml("i-pulse", t("sec.query"),
      fld("u_timeout", inp("u_timeout", u.timeout_s ?? 3, "num", { step: "0.5" }), { unit: t("unit.s") })
      + fld("u_retries", inp("u_retries", u.retries ?? 1, "num"), { label: "cfg.retries", row: "for-snmp" })
      + fld("u_nominal_w", inp("u_nominal_w", u.nominal_power_w, "num"), { unit: t("unit.w") }))
    + sectionHtml("i-power", t("sec.poweroff"),
      fld("u_poff_on", chk("u_poff_on", po.enabled))
      + fld("u_poff_cmd", sel("u_poff_cmd", POWER_OFF_CMDS, po.command || "shutdown.return"), { label: "cfg.poffCmd" })
      + fld("u_poff_delay", inp("u_poff_delay", po.delay_s ?? 300, "num"), { unit: t("unit.s") })
      + `<div class="u_poff_warn">${noteHtml("hot", esc(t("warn.poff_user")) + " " + docLink("nut-poweroff"), "u_poff_user")}${
        noteHtml("hot", esc(t("warn.u_poff_delay")))}</div>`
      + lineHtml({ html: `<div class="row">${btnHtml("u_poff_check", "i-list", t("btn.poff_check"))}${btnHtml("u_poff_test", "i-power", t("btn.poff_test"))}</div>
        <p class="fmsg u_poff_msg" role="status" hidden></p><pre class="u_poff_cmds code-out" hidden></pre>` }),
      { cls: "u_poff for-nut" })
    + sectionHtml("i-power", t("sec.overrides"),
      `<p class="lead">${esc(t("hint.overrides"))}</p>`
      + fld("o_obs", inp("o_obs", ov.on_battery_seconds, "num"), { unit: t("unit.s"), icon: "i-bolt" })
      + fld("o_rbm", inp("o_rbm", ov.runtime_below_minutes, "num"), { unit: t("unit.min"), icon: "i-clock" })
      + fld("o_cbp", inp("o_cbp", ov.charge_below_percent, "num"), { unit: t("unit.percent"), icon: "i-batt" })
      + fld("o_obl", sel("o_obl", [["", ""], ["on", t("opt.obl_on")], ["off", t("opt.obl_off")]], triVal(ov.on_battery_low)), { icon: "i-battlow" })
      + fld("o_clm", inp("o_clm", ov.comm_loss_shutdown_after_min, "num"), { unit: t("unit.min"), icon: "i-nolink",
        under: remark("hot", esc(t("warn.comm_loss")), "o_clm_warn", true) })
      + fld("o_ksc", sel("o_ksc", [["", ""], ["on", t("common.yes")], ["off", t("common.no")]], triVal(ov.keep_shutdown_on_comm_loss)),
        { icon: "i-pause", under: remark("hot", esc(t("warn.keep_off")), "o_ksc_warn", true) }), { cls: "u_over" });
  const q = (s) => div.querySelector(s);
  const stored = currentConfig && (currentConfig.ups || []).find((x) => x.id === id);
  q(".u_poff_test").hidden = true;
  // Only what the chosen source needs is shown. Hidden, not cleared: switching back finds
  // the values as they were.
  const sync = () => {
    const ty = q(".u_type").value, v3 = q(".u_version").value === "v3";
    const rule = { "for-snmp": ty === "snmp", "for-nut": ty === "nut", "for-apcupsd": ty === "apcupsd",
      "for-v2c": ty === "snmp" && !v3, "for-v3": ty === "snmp" && v3 };
    Object.entries(rule).forEach(([cls, on]) => div.querySelectorAll("." + cls).forEach((e) => { e.hidden = !on; }));
    q(".typechange").hidden = !stored || (stored.type || "snmp") === ty;
    q(".u_poff_warn").hidden = !q(".u_poff_on").checked;
    q(".u_poff_user").hidden = !!q(".u_nut_user").value.trim();
    q(".o_clm_warn").hidden = !q(".o_clm").value;
    q(".o_ksc_warn").hidden = q(".o_ksc").value !== "off";
    setHints(div, ty);
    updSum();
  };
  const updSum = () => {
    q(".u_sum_name").textContent = q(".u_name").value.trim() || t(stored ? "nav.unnamed" : "nav.new_ups");
    q(".u_sum_sub").textContent = [t("src." + q(".u_type").value + "Short"), q(".u_host").value.trim()].filter(Boolean).join(", ");
  };
  [".u_version", ".u_poff_on", ".o_ksc"].forEach((c) => { q(c).onchange = sync; });
  q(".u_type").onchange = () => {
    // Carry the port over to the new type's default, unless the user typed their own.
    const portEl = q(".u_port");
    const known = Object.values(DEFAULT_PORTS).includes(Number(portEl.value));
    if (!portEl.value || known) portEl.value = DEFAULT_PORTS[q(".u_type").value];
    sync();
  };
  q(".u_name").oninput = () => { updSum(); renderHostUpsCheckboxes(); drawConfigTopology(); };
  [".u_host", ".u_nut_user", ".o_clm"].forEach((c) => { q(c).oninput = sync; });
  q(".u_test").onclick = () => testUps(div);
  q(".u_poff_check").onclick = () => checkPowerOff(div);
  q(".u_poff_test").onclick = () => testPowerOff(div);
  q(".u_del").onclick = () => {
    if (!removeEntry(div, "ups", q(".u_sum_name").textContent, stored)) return;
    renderHostUpsCheckboxes();
    drawConfigTopology();
  };
  $("upsList").appendChild(div);
  sync();
  applyTranslations(div);
  return div;
}

// Empty "own thresholds" show what applies instead: the value of the page "Triggers", as
// it is in the form right now.
function syncInherited() {
  document.querySelectorAll("#upsList .ups-cfg").forEach((div) => {
    [["o_obs", "th_on_battery_seconds"], ["o_rbm", "th_runtime_below_minutes"], ["o_cbp", "th_charge_below_percent"],
      ["o_clm", "th_comm_loss_shutdown_after_min"]].forEach(([own, global]) => {
      div.querySelector("." + own).placeholder = $(global).value.trim() || t("common.off");
    });
    div.querySelector('.o_obl option[value=""]').textContent = t($("th_on_battery_low").checked ? "opt.obl_global_on" : "opt.obl_global_off");
    div.querySelector('.o_ksc option[value=""]').textContent = t($("th_keep_shutdown_on_comm_loss").checked ? "opt.ksc_global_on" : "opt.ksc_global_off");
  });
}

function upsFromCard(div) {
  const q = (s) => div.querySelector(s);
  const numOr = (s) => { const v = q(s).value.trim(); return v === "" ? null : Number(v); };
  const tri = (s) => { const v = q(s).value; return v === "on" ? true : v === "off" ? false : null; };
  const type = q(".u_type").value;
  // Only the fields of the selected type are sent; the backend picks the model by "type".
  const base = {
    id: q(".u_id").value,
    name: q(".u_name").value.trim(),
    type,
    host: q(".u_host").value.trim(),
    port: Number(q(".u_port").value || DEFAULT_PORTS[type]),
    timeout_s: Number(q(".u_timeout").value || 3),
    nominal_power_w: numOr(".u_nominal_w"),
    overrides: {
      on_battery_seconds: numOr(".o_obs"),
      runtime_below_minutes: numOr(".o_rbm"),
      charge_below_percent: numOr(".o_cbp"),
      on_battery_low: tri(".o_obl"),
      comm_loss_shutdown_after_min: numOr(".o_clm"),
      keep_shutdown_on_comm_loss: tri(".o_ksc"),
    },
  };
  // apcupsd's network information server has no credentials and nothing else to set.
  if (type === "apcupsd") return base;
  if (type === "nut") {
    const np = q(".u_nut_pass").value;
    return Object.assign(base, {
      ups_name: q(".u_ups_name").value.trim(),
      username: q(".u_nut_user").value.trim(),
      password: np === "" ? SECRET_PLACEHOLDER : np,
      power_off: {
        enabled: q(".u_poff_on").checked,
        command: q(".u_poff_cmd").value,
        delay_s: Number(q(".u_poff_delay").value || 300),
      },
    });
  }
  const comm = q(".u_community").value, ap = q(".u_v3_auth_pass").value, pp = q(".u_v3_priv_pass").value;
  return Object.assign(base, {
    version: q(".u_version").value,
    mib: q(".u_mib").value,
    retries: Number(q(".u_retries").value || 0),
    community: comm === "" ? SECRET_PLACEHOLDER : comm,
    v3_user: q(".u_v3_user").value,
    v3_auth_proto: q(".u_v3_auth_proto").value,
    v3_auth_pass: ap === "" ? SECRET_PLACEHOLDER : ap,
    v3_priv_proto: q(".u_v3_priv_proto").value,
    v3_priv_pass: pp === "" ? SECRET_PLACEHOLDER : pp,
  });
}

function currentUpsList() {
  return Array.from(document.querySelectorAll("#upsList .ups-cfg"))
    .map(upsFromCard).filter((u) => u.host || u.name);
}

// One line per object (RFC 1628 OID or NUT variable), so a user can see exactly which one
// the UPS is missing. Status words come from the dictionary, the summary is the backend's
// English text (like every other API message).
function renderProbe(p) {
  const lines = (p.entries || []).map((e) => {
    const st = t("probe.st." + e.status, { err: e.error || "" });
    // 32 fits the longest vendor OID (APC PowerNet is 29 chars) plus a gap.
    return e.name.padEnd(32) + (e.oid || "").padEnd(e.oid ? 32 : 0) + st
      + (e.status === "ok" ? " = " + e.value : "");
  });
  return [t("probe.head", { ok: p.ok_count, n: p.total })].concat([p.summary || "", ""]).concat(lines).join("\n");
}

const UPS_SOURCE_NAMES = { mains: "state.ups_mains", battery: "state.ups_battery" };

async function testUps(div) {
  const msg = div.querySelector(".u_msg"), wrap = div.querySelector(".u_diagwrap");
  say(msg, "busy", t("msg.testing"));
  wrap.hidden = true;
  try {
    const r = await api("/api/test/ups", "POST", upsFromCard(div));
    const v = (x) => x === null || x === undefined ? "–" : x;
    sayTested(msg, r.reachable, r.reachable
      ? t("res.ups_ok", { source: UPS_SOURCE_NAMES[r.power_source] ? t(UPS_SOURCE_NAMES[r.power_source]) : v(r.power_source),
        battery: v(r.battery_status), minutes: v(r.runtime_remaining_min), percent: v(r.battery_charge_pct) })
      : t("res.ups_fail", { err: r.error || "" }));
    if (r.probe) {
      showDiag(wrap, renderProbe(r.probe), !r.reachable || r.probe.ok_count < r.probe.total
        || (r.probe.missing_triggers || []).length > 0);
      // A threshold that can never fire is worse than a visible error: say so up front.
      if (r.reachable && (r.probe.missing_triggers || []).length) {
        msg.insertAdjacentHTML("beforeend", remark("hot", esc(t("warn.missing_triggers",
          { list: r.probe.missing_triggers.map((x) => t("probe.trg." + x)).join(", ") }))));
      }
    }
  } catch (e) { sayTested(msg, false, e.message); }
}

// UPS power-off (#45): show LIST CMD, and offer the test only where the backend says it
// can run (shutdown.stop listed and ups.timer.shutdown published).
async function checkPowerOff(div) {
  const msg = div.querySelector(".u_poff_msg"), pre = div.querySelector(".u_poff_cmds");
  const btn = div.querySelector(".u_poff_test");
  say(msg, "busy", t("msg.testing"));
  btn.hidden = true;
  try {
    const r = await api("/api/test/ups/power-off/check", "POST", upsFromCard(div));
    say(msg, r.ok === false ? "bad" : "ok", r.message);
    pre.textContent = t("cfg.poffListCmd") + "\n" + ((r.commands || []).join("\n") || "—");
    pre.hidden = false;
    btn.hidden = !r.test_available;
  } catch (e) { say(msg, "bad", e.message); pre.hidden = true; }
}

async function testPowerOff(div) {
  if (!confirm(t("confirm.powerOffTest"))) return;
  const msg = div.querySelector(".u_poff_msg");
  say(msg, "busy", t("msg.testing"));
  try {
    const r = await api("/api/test/ups/power-off", "POST", upsFromCard(div));
    say(msg, r.ok ? "ok" : "bad", r.message);
  } catch (e) { say(msg, "bad", e.message); }
}

// "3 polls" says nothing on its own — spell out what it means in seconds at the current
// mains interval, since this value alone decides when a connection loss is notified.
function updateUnreachableHint() {
  const polls = Number($("th_unreachable_alarm_after_polls").value), every = Number($("th_poll_interval_normal_s").value);
  const el = $("th_unreachable_alarm_after_polls_h");
  el.hidden = !(polls > 0 && every > 0);
  el.querySelector(".hint-t").textContent = t("hint.th_unreachable_alarm_after_polls", { polls, total: polls * every });
}

// The cluster thresholds only mean anything once a host is marked as a cluster member —
// showing them otherwise would suggest the appliance does something it does not.
function syncClusterThresholds() {
  const block = $("clusterThresholds");
  if (!block) return;
  block.hidden = !document.querySelector("#hostRows .h_cluster:checked");
  const box = $("applianceBox");
  // Only the guest stop (on its own, or as part of the Ceph option) stops guests, and only
  // then does it matter which guest we are. Site failover needs the box too: it is where
  // the appliance is pinned to "outside the cluster".
  if (box) box.hidden = !guestStopRow() && !siteFailoverOn;
  updateClusterBudgetHint();
}

// --- site failover (4.4.0) -----------------------------------------------------
// True while the form holds two or more sites. Kept as state rather than recomputed in
// applianceChoice(), which runs on every card and every save.
let siteFailoverOn = false;
// What was chosen before the sites took over, or null. While the name of the second room is
// being typed it counts as another room for a moment, and that must not cost the choice.
let pickBeforeSites = null;

// The sites as the form has them now: enabled PVE cards ticked as cluster members that
// carry a site. The same reading as AppConfig.cluster_sites(), so the form locks exactly
// what the save would otherwise refuse.
function formSites() {
  const sites = {};
  const unsited = [];
  document.querySelectorAll("#hostRows .host-cfg").forEach((el) => {
    if (el.querySelector(".h_type").value !== "pve") return;
    if (!el.querySelector(".h_enabled").checked || !el.querySelector(".h_cluster").checked) return;
    const name = el.querySelector(".h_name").value.trim() || t("nav.new_target");
    const site = el.querySelector(".h_site").value.trim();
    if (site) (sites[site] = sites[site] || []).push(name);
    else unsited.push(name);
  });
  return { sites, unsited, failover: Object.keys(sites).length >= 2 };
}

// One line per card says who belongs where, so a forgotten node is visible without
// opening every card; "as a unit" is locked, because the sites decide that now.
function syncSites() {
  const fs = formSites();
  const dl = $("siteList");
  if (dl) dl.innerHTML = Object.keys(fs.sites).map((s) => `<option value="${esc(s)}"></option>`).join("");
  const summary = Object.entries(fs.sites).map(([s, n]) => `${s} (${n.join(", ")})`).join(" · ");
  document.querySelectorAll("#hostRows .host-cfg").forEach((el) => {
    const state = el.querySelector(".h_sitestate");
    if (!state) return;
    const mine = el.querySelector(".h_site").value.trim();
    if (fs.failover) {
      state.textContent = t("host.siteState", { sites: summary })
        + (fs.unsited.length ? " · " + t("host.siteUnsited", { nodes: fs.unsited.join(", ") }) : "");
      state.hidden = false;
    } else {
      state.textContent = mine ? t("host.siteOne") : "";
      state.hidden = !mine;
    }
    el.querySelector(".h_cluster_shutdown_all").disabled = fs.failover;
    el.querySelector(".h_unitbysite").hidden = !fs.failover;
    el.querySelector(".h_sitequorum").hidden = !fs.failover;
    if (fs.failover) el.querySelector(".h_unitwarn").hidden = true;
  });
  syncApplianceForSites(fs.failover);
}

// With site failover the appliance has to run outside the cluster (the backend refuses
// anything else), so the choice is pinned rather than left to be rejected on save.
function syncApplianceForSites(on) {
  const changed = on !== siteFailoverOn;
  siteFailoverOn = on;
  const sel = $("ap_self_pick");
  if (sel) {
    if (on) {
      if (sel.value !== "external") pickBeforeSites = sel.value;
      sel.value = "external";
    } else if (pickBeforeSites !== null) {
      sel.value = pickBeforeSites;
      pickBeforeSites = null;
    }
    sel.disabled = on;
  }
  const show = (id, v) => { const e = $(id); if (e) e.hidden = !v; };
  show("ap_sitenote", on);
  show("ap_cephwarn", !on);
  show("ap_reload", !on);
  const box = $("applianceBox");
  if (box) box.hidden = !guestStopRow() && !on;
  if (changed) onApplianceChange();
}

// First host card on which the cluster-wide guest stop is in effect: ticked by itself, or
// included by the Ceph option. Only cards that are cluster members count.
function guestStopRow() {
  return [...document.querySelectorAll("#hostRows .host-cfg")].find((el) => {
    const on = (cls) => { const c = el.querySelector(cls); return !!(c && c.checked); };
    return on(".h_cluster") && (on(".h_cluster_ceph") || on(".h_cluster_guest_stop"));
  }) || null;
}

// --- the appliance's own guest ----------------------------------------------
// Picked from a list, never typed: a wrong vmid means the appliance shuts ITSELF down in
// the middle of an outage. applianceGuests holds the last list the API returned.
let applianceGuests = [];
// What the config actually holds. The list needs a reachable cluster, so the settings
// page routinely opens without one — and then the node behind the stored vmid is only
// known from here. Without this fallback, opening settings and pressing Save would write
// an empty self_node back and silently unpick the node that has to shut down last.
let applianceStored = { vmid: null, node: "", external: false };

function applianceChoice() {
  if (siteFailoverOn) return { vmid: null, node: "", external: true };
  const sel = $("ap_self_pick");
  if (!sel) return { ...applianceStored };
  if (sel.value === "external") return { vmid: null, node: "", external: true };
  if (!sel.value) return { vmid: null, node: "", external: false };
  const vmid = Number(sel.value);
  const g = applianceGuests.find((x) => x.vmid === vmid);
  const node = g ? g.node : (applianceStored.vmid === vmid ? applianceStored.node : "");
  return { vmid, node, external: false };
}

// The node carrying the appliance is exactly the one that has to be shut down last, so
// the "this host" tick is derived from the pick rather than maintained twice. Without a
// pick (standalone PVE, PBS, Docker, bare metal) it stays a manual switch.
function syncThisHostFromAppliance(el) {
  const chk = el.querySelector(".h_this");
  const note = el.querySelector(".h_thisderived");
  // A node with a site can never carry the appliance once site failover is on: the
  // appliance runs outside the cluster then (see syncApplianceForSites).
  if (siteFailoverOn && el.querySelector(".h_site").value.trim()) {
    if (chk.checked) chk.dataset.own = "1";
    chk.checked = false;
    chk.disabled = true;
    note.hidden = true;
    el.querySelector(".h_orderlbl").hidden = false;
    return;
  }
  const { node, external } = applianceChoice();
  if (chk.dataset.own) { chk.checked = true; delete chk.dataset.own; }
  if (!node || external) {
    chk.disabled = false;
    note.hidden = true;
    return;
  }
  // Only a Proxmox VE node carries guests; another target may well have the same name.
  const mine = el.querySelector(".h_type").value === "pve" && el.querySelector(".h_name").value.trim() === node;
  chk.checked = mine;
  chk.disabled = true;
  note.hidden = !mine;
}

function renderApplianceGuests(sel, guests, chosen) {
  applianceGuests = guests || [];
  sel.innerHTML = "";
  const add = (value, label) => {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = label;
    sel.appendChild(o);
  };
  add("", t("appl.pickNone"));
  applianceGuests.forEach((g) =>
    add(String(g.vmid), `${g.vmid} — ${g.name || "?"} (${g.type === "lxc" ? "CT" : "VM"}, ${g.node})`));
  add("external", t("appl.pickExternal"));
  // A previously stored vmid that is no longer in the list must NOT silently fall back to
  // "none": that reads as "nothing configured" when the truth is "the selection is gone".
  if (chosen.external) sel.value = "external";
  else if (chosen.vmid != null) {
    if (!applianceGuests.some((g) => g.vmid === chosen.vmid))
      add(String(chosen.vmid), t("appl.pickMissing", { vmid: chosen.vmid }));
    sel.value = String(chosen.vmid);
  } else sel.value = "";
}

async function loadApplianceGuests() {
  const state = $("ap_self_state");
  const row = guestStopRow();
  if (!row) { say(state, "hint", t("msg.ap_need_host")); return; }
  say(state, "busy", t("appl.loading"));
  try {
    const r = await api("/api/cluster/guests", "POST", hostFromRow(row));
    if (!r.ok) { say(state, "bad", r.message || t("appl.failed")); return; }
    renderApplianceGuests($("ap_self_pick"), r.guests, applianceChoice());
    const det = r.detected || {};
    say(state, "ok", det.label ? t("appl.detected", { guest: det.label }) : r.message);
    onApplianceChange();
    syncWarnings();
  } catch (e) {
    say(state, "bad", String(e.message || e));
  }
}

function onApplianceChange() {
  document.querySelectorAll("#hostRows .host-cfg").forEach((el) => {
    el._syncFlags();   // the notes about the own guest, "this host" and the title
  });
  renderShutdownSequence();
}
$("ap_self_pick").onchange = onApplianceChange;
$("ap_reload").onclick = loadApplianceGuests;

// What the preparation takes at most before the first node shuts down, as one number:
// the trigger has to act early enough for it. The guest term
// only where the guest stop is on, exactly like engine.shutdown_budget() counts it.
function updateClusterBudgetHint() {
  const prep = getNum("th_cluster_prep_timeout_s") || 60;
  const guests = guestStopRow() ? (getNum("th_cluster_guest_shutdown_timeout_s") || 300) : 0;
  $("th_cluster_total_hint").querySelector("span").textContent = t("warn.cluster_total", { total: prep + guests });
}

function renderHosts(hosts) {
  $("hostRows").replaceChildren();
  hosts.forEach((h) => addHostRow(h, false));
}

function addHostRow(h, isNew) {
  h = h || {};
  const type = h.type || "pve";
  // Stable identity: what the backend matches the stored token secret on, and what the
  // engine latches a shutdown against. A new card gets one here so it survives the first
  // save; an existing one keeps whatever the backend assigned.
  const hostId = h.id || nextHostId();
  const el = entryElement("target:" + hostId, "host-cfg");
  // Remember the desired feeds so renderHostUpsCheckboxes() can preselect them.
  el.dataset.feeds = h.ups_ids ? JSON.stringify(h.ups_ids) : (isNew ? "ALL" : "[]");
  const sshCommands = [...Object.entries(SSH_PRESETS).map(([k, v]) => [k, t("host.sshPreset." + k) + " — " + v]),
    ["custom", t("host.sshPreset.custom")]];
  el.innerHTML = entryHead("h", hostId, t("btn.test"), true) + `
    <input type="hidden" class="h_ssh_keyref" value="" />
    <input type="hidden" class="h_ssh_pub" value="${esc(h.public_key || "")}" />
    <input type="hidden" class="h_ssh_haskey" value="${h.private_key === SECRET_PLACEHOLDER ? "1" : ""}" />
    <input type="hidden" class="h_ssh_hostkey" value="${esc(h.host_key || "")}" />`
    + sectionHtml("i-key", t("sec.access"),
      fld("h_type", sel("h_type", HOST_TYPES, type), { label: "host.type", variant: type,
        under: under(docLink("token-pve", t("msg.host_doc"), "h_hintdoc")) + remark("hot", esc(t("warn.type_change")), "typechange", true) })
      + fld("h_name", inp("h_name", h.name), { label: "host.name", variant: type })
      + fld("h_url", inp("h_url", h.api_url, "long"), { label: "host.apiurl", variant: type, row: "h_urllbl",
        under: remark("hot", esc(t("warn.dup_url")), "h_dupurl", true) })
      + fld("h_token_id", inp("h_token_id", h.token_id, "long", { autocomplete: "off" }), { label: "host.tokenId", variant: type, row: "h_tokenrow" })
      + fld("h_token_secret", secret("h_token_secret", h.token_secret), { label: "host.tokenSecret", row: "h_tokenrow" })
      + fld("h_verify", chk("h_verify", h.verify_tls), { row: "h_verifylbl" })
      // SSH (any machine with an SSH server).
      + fld("h_ssh_host", inp("h_ssh_host", h.host, "mid", { placeholder: "10.0.0.30" }), { label: "host.sshHost", row: "h_ssh" })
      + fld("h_ssh_port", inp("h_ssh_port", h.port || 22, "num"), { label: "host.sshPort", row: "h_ssh" })
      + fld("h_ssh_user", inp("h_ssh_user", h.username, "mid", { placeholder: "upsshutdown", autocomplete: "off" }), { label: "host.sshUser", row: "h_ssh" })
      + fld("h_ssh_auth", sel("h_ssh_auth", [["key", t("host.sshAuthKey")], ["password", t("host.sshAuthPw")]], h.auth || "key"),
        { label: "host.sshAuth", row: "h_ssh" })
      + fld("h_ssh_pw", secret("h_ssh_pw", h.password), { label: "host.sshPw", row: "h_ssh_pwlbl" })
      + lineHtml({ label: t("lbl.h_ssh_hostkey"), row: "h_ssh hostkey", html: `<p class="fmsg h_ssh_hkstate"></p>
        <button type="button" class="btn h_ssh_hkaccept" hidden>${svgIcon("i-check")}<span></span></button>` }))
    // The private key never reaches this page: "Generate" leaves it on the appliance and
    // hands back a reference plus the public half (see main.api_ssh_keygen); a pasted key
    // is sent like any other secret.
    + sectionHtml("i-lock", t("sec.key"),
      lineHtml({ row: "sshkey", html: `<p class="fmsg h_ssh_keystate"></p>` })
      + fld("h_ssh_ak", `<textarea class="h_ssh_ak" readonly rows="3"></textarea>`, { row: "h_ssh_aklbl", wide: true })
      + lineHtml({ html: `<div class="row">${btnHtml("h_ssh_copy", "i-copy", t("btn.copy"))}${btnHtml("h_ssh_gen", "i-key", t("btn.ssh_gen"))}${
        btnHtml("h_ssh_pastebtn", "", t("btn.ssh_paste"), "quiet")}</div>` })
      + fld("h_ssh_paste", `<textarea class="h_ssh_paste" rows="4" autocomplete="off" spellcheck="false" placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"></textarea>`,
        { label: "btn.ssh_paste", row: "h_ssh_pastewrap", wide: true, hidden: true }),
      { cls: "h_ssh_keyblk" })
    + sectionHtml("i-term", t("sec.command"),
      fld("h_ssh_sudo", sel("h_ssh_sudo", [["none", t("host.sshSudoNone")], ["nopasswd", t("host.sshSudoNopasswd")],
        ["password", t("host.sshSudoPw")]], h.sudo || "none"), { label: "host.sshSudo" })
      + fld("h_ssh_preset", sel("h_ssh_preset", sshCommands, h.command_preset || "systemd"), { label: "host.sshCmd" })
      + fld("h_ssh_cmd", inp("h_ssh_cmd", h.command, "long", { placeholder: "/usr/sbin/poweroff" }), { label: "host.sshOwn", row: "h_ssh_cmdlbl" })
      + lineHtml({ label: t("lbl.h_ssh_runs"), html: `<code class="code-out h_ssh_cmdshow"></code>` })
      + noteHtml("hot", esc(t("warn.ssh_hard")), "h_ssh_hard", true), { cls: "h_ssh" })
    + sectionHtml("i-plug", t("sec.power"),
      fieldHtml({ group: true, label: t("lbl.h_feed"), hintName: "h_feed", hint: hintText("h_feed"), ctl: `<div class="feeds h_feeds"></div>`,
        under: remark("info", esc(t("msg.feeds_all")), "h_feedsall", true) })
      + fld("h_policy", sel("h_policy", [["all", t("opt.policy_all")], ["any", t("opt.policy_any")]], h.ups_policy || "all"),
        { variant: h.ups_policy || "all" })
      + fld("h_order", inp("h_order", h.order || 0, "num"), { row: "h_orderlbl" })
      + fld("h_enabled", chk("h_enabled", h.enabled !== false), { label: "host.enabled",
        under: remark("hot", esc(t("warn.target_off")), "h_off", true) })
      + fld("h_this", chk("h_this", h.this_host), { row: "h_thislbl", under: remark("info", esc(t("msg.this_derived")), "h_thisderived", true) }))
    // The two sub-switches are listed in the order the steps actually run — HA disarm
    // first, then the guests, then the Ceph part — because that order is load-bearing
    // (disarming after the guests would let the HA manager restart them) and a list that
    // contradicts it teaches the wrong mental model.
    + sectionHtml("i-cluster", t("sec.cluster"),
      fld("h_cluster", chk("h_cluster", h.cluster))
      + `<div class="h_clusteropts">`
      + noteHtml("info", esc(t("msg.cluster_scope")) + " " + docLink("cluster-privs"))
      // Site failover (4.4.0): a free label per node, empty by default. Two or more sites
      // switch it on (see PveHostConfig.cluster_site); one alone does nothing. First in
      // the group because it decides what "as a unit" below still means.
      + fld("h_site", inp("h_site", h.cluster_site, "mid", { list: "siteList", maxlength: 32, placeholder: t("host.sitePh") }),
        { under: under("", "h_sitestate", true) + remark("info", esc(t("msg.site_quorum")) + " " + docLink("cluster-sites"), "h_sitequorum", true) })
      // Defaults to ON (see PveHostConfig.cluster_shutdown_all), hence "!== false". It
      // keeps the shutdown in step with the preparation, which is cluster-wide either way
      // — see the comment on the config field.
      + fld("h_cluster_shutdown_all", chk("h_cluster_shutdown_all", h.cluster_shutdown_all !== false),
        { under: remark("info", esc(t("msg.unit_by_site")), "h_unitbysite", true) + remark("hot", esc(t("warn.unit_off")), "h_unitwarn", true) })
      + fld("h_cluster_ha_disarm", chk("h_cluster_ha_disarm", h.cluster_ha_disarm !== false),
        { under: remark("hot", esc(t("warn.sys_console")), "h_consolewarn", true) })
      + noteHtml("hot", esc(t("warn.needs_92")))
      // The cluster-wide guest stop (#43): runs after the HA disarm and before the Ceph
      // flags, hence its place between the two. Defaults to OFF (see
      // PveHostConfig.cluster_guest_stop). With Ceph ticked it is shown ticked and locked
      // — the Ceph option includes it — while the card's own value is kept in data-own, so
      // unticking Ceph brings back what was set before.
      + fld("h_cluster_guest_stop", chk("h_cluster_guest_stop", h.cluster_guest_stop, { "data-own": h.cluster_guest_stop ? "1" : "" }),
        { under: under(esc(t("msg.guests_by_ceph")), "h_guestbyceph", true)
          + remark("hot", esc(t("warn.guests_self")) + " " + docLink("cluster-guests"), "h_guestnote", true)
          + remark("hot", esc(t("warn.guests_ha")), "h_guestha", true) })
      // Ceph defaults to OFF (see PveHostConfig.cluster_ceph), so plain truthiness —
      // "!== false" would tick it on every newly added card. This one switch covers the
      // whole hyper-converged procedure: stopping every guest first, then the flags. It
      // switches the guest stop above on by itself — with Ceph it is not optional, and a
      // tick whose absence hangs the cluster is a trap.
      + fld("h_cluster_ceph", chk("h_cluster_ceph", h.cluster_ceph), { under: under(docLink("cluster-ceph"), "h_cephnote", true) })
      + `<p class="under">${esc(t("msg.cluster_after"))}</p></div>`,
      { cls: "clusterbox", beta: true });
  const q = (s) => el.querySelector(s);
  const stored = currentConfig && (currentConfig.hosts || []).find((x) => x.id === hostId);
  const updSum = () => {
    const ty = q(".h_type").value;
    q(".h_sum_name").textContent = (q(".h_name").value.trim() || t(stored ? "nav.unnamed" : "nav.new_target")) + (q(".h_this").checked ? " ★" : "");
    // Cluster membership belongs in the head for the same reason the ★ does: it changes
    // what happens at shutdown. The discovered name is used when the engine has one, the
    // plain word until then.
    const inCluster = ty === "pve" && q(".h_cluster").checked;
    q(".h_sum_sub").textContent = [hostTypeLabel(ty),
      inCluster ? CLUSTER_NAMES[q(".h_id").value] || t("sec.cluster") : "",
      inCluster ? q(".h_site").value.trim() : "",
      q(".h_enabled").checked ? "" : t("nav.inactive")].filter(Boolean).join(" · ");
  };
  // Kept on the element so a later status refresh can redraw every summary: the cluster
  // name arrives from the API, not from the form.
  el._updSum = updSum;
  // Everything that reads differently per product: the name field is a real node name on
  // PVE but only a label on PBS, and each has its own port, token realm and manual anchor.
  const toggleHostType = () => {
    const ty = q(".h_type").value;
    const pbs = ty === "pbs";
    const sshTy = ty === "ssh";
    q(".h_name").placeholder = sshTy ? "nas01" : pbs ? "Backup-Server" : "pve01";
    q(".h_url").placeholder = pbs ? "https://10.0.0.20:8007" : "https://10.0.0.10:8006";
    q(".h_token_id").placeholder = pbs ? "ups@pbs!shutdown" : "ups@pve!shutdown";
    // API fields for the API targets, the SSH section for SSH. Hidden, not cleared:
    // switching the type back finds the values as they were (the backend keeps only the
    // fields of the type that is saved).
    el.querySelectorAll(".h_urllbl, .h_tokenrow, .h_verifylbl").forEach((e) => { e.hidden = sshTy; });
    el.querySelectorAll(".h_ssh").forEach((e) => { e.hidden = !sshTy; });
    q(".h_hintdoc").dataset.manual = sshTy ? "ssh" : pbs ? "token-pbs" : "token-pve";
    q(".typechange").hidden = !stored || (stored.type || "pve") === ty;
    setHints(el, ty);
    syncSsh();
    applyTranslations(el);  // points the manual links to the current language's file
    syncFlags();
  };
  // Which of the flags can apply at all. Order matters here: the "this host" rule may
  // clear the tick, and the order field has to come back in the same pass.
  const syncFlags = () => {
    const pbs = q(".h_type").value === "pbs";
    const notPve = q(".h_type").value !== "pve";
    // An LXC never runs on a Backup Server, so "this host" cannot apply there. In a
    // Docker deployment the container may well sit on the PBS — and then the mark
    // matters, or the appliance kills itself midway through the sequence.
    const impossible = pbs && deployment !== "docker";
    q(".h_thislbl").hidden = impossible;
    // Clear it as well: hostFromRow() still reads the checkbox, and a hidden tick
    // would keep being submitted.
    if (impossible) q(".h_this").checked = false;
    syncThisHostFromAppliance(el);
    // "This host" is the first sort key, so it beats the number outright — a marked
    // host is last whatever it says. Hide the field rather than let it suggest an
    // effect it does not have. The value is kept, so unticking restores it.
    q(".h_orderlbl").hidden = q(".h_this").checked;
    q(".h_off").hidden = q(".h_enabled").checked;
    // A Backup Server or an SSH machine is never part of a PVE cluster, so the whole
    // group is PVE-only. Unlike "this host" the values are NOT cleared: switching a card
    // back to PVE should find the cluster settings as they were.
    q(".clusterbox").hidden = notPve;
    // The sub-switches only mean anything once the host is marked as a cluster member.
    q(".h_clusteropts").hidden = !q(".h_cluster").checked;
    const ceph = q(".h_cluster_ceph").checked, disarm = q(".h_cluster_ha_disarm").checked;
    q(".h_cephnote").hidden = !ceph;
    q(".h_consolewarn").hidden = !disarm;
    // The Ceph option includes the guest stop: show it ticked and locked, but keep the
    // card's own value for the moment Ceph is unticked again.
    const gs = q(".h_cluster_guest_stop");
    if (ceph && !gs.disabled) {
      gs.dataset.own = gs.checked ? "1" : "";
      gs.checked = true;
      gs.disabled = true;
    } else if (!ceph && gs.disabled) {
      gs.checked = gs.dataset.own === "1";
      gs.disabled = false;
    }
    q(".h_guestbyceph").hidden = !ceph;
    // Guests are only stopped once the appliance knows which one it is itself, and where
    // HA manages them, only after HA was disarmed.
    const { vmid, external } = applianceChoice();
    q(".h_guestnote").hidden = !gs.checked || vmid !== null || external;
    q(".h_guestha").hidden = !gs.checked || disarm;
    // Only a problem when the two halves can disagree: the preparation is cluster-wide,
    // so a partial shutdown is what leaves nodes stranded. Worth shouting about once the
    // guests are stopped cluster-wide, which then happens for nothing on the survivors.
    q(".h_unitwarn").hidden = q(".h_cluster_shutdown_all").checked || !gs.checked;
    updSum();
    // Sites are a property of the whole form (two cards make a failover), so every card
    // change re-reads them all. Cheap: a handful of cards.
    syncSites();
  };
  // The SSH section: which fields apply, the exact command, the authorized_keys line and
  // the state of the key and of the host key.
  const syncSsh = () => {
    const ssh = q(".h_type").value === "ssh";
    const auth = q(".h_ssh_auth").value;
    const sudo = q(".h_ssh_sudo").value;
    const preset = q(".h_ssh_preset").value;
    q(".h_ssh_keyblk").hidden = !ssh || auth !== "key";
    q(".h_ssh_pwlbl").hidden = !ssh || (auth !== "password" && sudo !== "password");
    q(".h_ssh_cmdlbl").hidden = preset !== "custom";
    const base = preset === "custom" ? q(".h_ssh_cmd").value.trim() : (SSH_PRESETS[preset] || "");
    const cmd = sshRemoteCommand(preset, q(".h_ssh_cmd").value, sudo);
    q(".h_ssh_cmdshow").textContent = cmd || "–";
    q(".h_ssh_hard").hidden = !SSH_HARD_PATTERNS.some((re) => re.test(base));
    const pub = q(".h_ssh_pub").value.trim();
    const escCmd = cmd.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    q(".h_ssh_ak").value = pub ? (cmd ? `restrict,command="${escCmd}" ${pub}` : pub) : "";
    q(".h_ssh_aklbl").hidden = q(".h_ssh_copy").hidden = !pub;
    const ks = q(".h_ssh_keystate");
    if (q(".h_ssh_keyref").value) say(ks, "hint", t("warn.sshkey_new", { fp: q(".h_ssh_keyref").dataset.fp || "" }));
    else if (q(".h_ssh_paste").value.trim()) say(ks, "ok", t("msg.sshkey_pasted"));
    else if (q(".h_ssh_haskey").value) say(ks, "ok", t("msg.sshkey_stored"));
    else say(ks, "hint", t("warn.sshkey_none"));
    const hk = q(".h_ssh_hostkey").value.trim();
    if (hk) say(q(".h_ssh_hkstate"), "ok", t("msg.hostkey_pinned", { alg: hk.split(" ")[0], tail: "…" + hk.slice(-12) }));
    else say(q(".h_ssh_hkstate"), "hint", t("warn.hostkey_none"));
  };
  [".h_ssh_auth", ".h_ssh_sudo", ".h_ssh_preset"].forEach((c) => { q(c).onchange = syncSsh; });
  q(".h_ssh_cmd").oninput = syncSsh;
  q(".h_ssh_paste").oninput = () => {
    // A pasted key replaces a generated one; its public half arrives with the next test.
    q(".h_ssh_keyref").value = "";
    q(".h_ssh_pub").value = "";
    syncSsh();
  };
  q(".h_ssh_pastebtn").onclick = () => {
    q(".h_ssh_pastewrap").hidden = false;
    q(".h_ssh_paste").focus();
  };
  q(".h_ssh_copy").onclick = () => copyText(q(".h_ssh_ak"), q(".h_ssh_copy"));
  q(".h_ssh_gen").onclick = async () => {
    const has = q(".h_ssh_haskey").value || q(".h_ssh_keyref").value;
    if (has && !confirm(t("confirm.ssh_gen"))) return;
    try {
      const r = await api("/api/ssh/keygen", "POST", { name: q(".h_name").value.trim() });
      const ref = q(".h_ssh_keyref");
      ref.value = r.private_key;
      ref.dataset.fp = r.fingerprint || "";
      q(".h_ssh_pub").value = r.public_key;
      q(".h_ssh_paste").value = "";
      syncSsh();
      formChanged(el);
    } catch (err) { say(q(".h_ssh_keystate"), "bad", err.message); }
  };
  q(".h_ssh_hkaccept").onclick = () => {
    const btn = q(".h_ssh_hkaccept");
    q(".h_ssh_hostkey").value = btn.dataset.key || "";
    btn.hidden = true;
    syncSsh();
    formChanged(el);
    say(q(".h_msg"), "ok", t("msg.hostkey_taken"));
  };
  el._syncSsh = syncSsh;
  el._syncFlags = syncFlags;
  q(".h_del").onclick = () => {
    if (!removeEntry(el, "target", q(".h_sum_name").textContent, stored)) return;
    drawConfigTopology();
    syncDuplicateUrls();
    syncSites();
    syncClusterThresholds();
  };
  q(".h_test").onclick = () => testHost(el);
  q(".h_name").oninput = () => { updSum(); drawConfigTopology(); syncSites(); };
  q(".h_site").oninput = () => { updSum(); syncSites(); syncClusterThresholds(); };
  q(".h_url").oninput = syncDuplicateUrls;
  q(".h_this").onchange = () => { syncFlags(); drawConfigTopology(); };
  q(".h_policy").onchange = () => { setHint(q(".h_policy").closest(".field"), "h_policy", q(".h_policy").value); drawConfigTopology(); };
  ["h_cluster", "h_cluster_ceph", "h_cluster_guest_stop"].forEach((c) => {
    q("." + c).onchange = () => { syncFlags(); syncClusterThresholds(); };
  });
  q(".h_cluster_shutdown_all").onchange = syncFlags;
  q(".h_cluster_ha_disarm").onchange = syncFlags;
  // The number does not touch the supply preview, but it does change the shutdown
  // sequence shown next to it.
  q(".h_order").oninput = renderShutdownSequence;
  q(".h_enabled").onchange = () => {
    syncFlags();
    drawConfigTopology();
    syncDuplicateUrls();
  };
  q(".h_type").onchange = () => {
    // Carry the URL over to the new type's default port, unless the user typed their own.
    const ty = q(".h_type").value;
    const urlEl = q(".h_url");
    const known = Object.values(HOST_DEFAULT_PORTS).map(String);
    if (HOST_DEFAULT_PORTS[ty]) {
      urlEl.value = urlEl.value.replace(/:(\d+)\/?$/, (m, port) =>
        known.includes(port) ? ":" + HOST_DEFAULT_PORTS[ty] : m);
    }
    toggleHostType();
    drawConfigTopology();
    syncDuplicateUrls();
    syncClusterThresholds();
  };
  $("hostRows").appendChild(el);
  toggleHostType();
  syncDuplicateUrls();
  return el;
}

// The clipboard API needs HTTPS, which this appliance does not have: select and copy.
function copyText(area, btn) {
  area.focus();
  area.select();
  if (!document.execCommand("copy")) return;   // the text stays selected for Ctrl+C
  const label = btn.querySelector("span"), before = label.textContent;
  label.textContent = t("msg.copied");
  setTimeout(() => { label.textContent = before; }, 2000);
}

// Two enabled entries behind one API URL are almost always a copy-paste slip (row
// duplicated, IP not adjusted) — and the one case where the shutdown still has to be
// addressed by the configured node name, because PVE's proxying is then the only thing
// telling the entries apart. Flagged while editing, and again by the self-test for configs
// that arrive by backup import and never pass through this form.
function syncDuplicateUrls() {
  const rows = Array.from(document.querySelectorAll("#hostRows .host-cfg"));
  const count = {};
  // API targets only, like AppConfig.duplicate_api_urls(): an SSH card has no URL.
  const isApi = (tr) => tr.querySelector(".h_type").value !== "ssh";
  rows.forEach((tr) => {
    if (!tr.querySelector(".h_enabled").checked || !isApi(tr)) return;
    const url = tr.querySelector(".h_url").value.trim().replace(/\/+$/, "").toLowerCase();
    if (url) count[url] = (count[url] || 0) + 1;
  });
  rows.forEach((tr) => {
    const url = tr.querySelector(".h_url").value.trim().replace(/\/+$/, "").toLowerCase();
    const dupe = isApi(tr) && tr.querySelector(".h_enabled").checked && count[url] > 1;
    tr.querySelector(".h_dupurl").hidden = !dupe;
  });
}

// (Re)build the per-host UPS feed checkboxes from the current UPS list, preserving selection.
function renderHostUpsCheckboxes() {
  const ups = upsMeta();
  document.querySelectorAll("#hostRows .host-cfg").forEach((tr) => {
    const cell = tr.querySelector(".h_feeds");
    if (!cell) return;
    let selected;
    const existing = cell.querySelectorAll(".h_feed");
    if (existing.length) {
      selected = new Set(Array.from(existing).filter((c) => c.checked).map((c) => c.value));
    } else if (tr.dataset.feeds === "ALL") {
      selected = new Set(ups.map((u) => u.id));
    } else {
      selected = new Set(JSON.parse(tr.dataset.feeds || "[]"));
    }
    cell.innerHTML = ups.map((u) =>
      `<label class="check"><input type="checkbox" class="h_feed" value="${esc(u.id)}" ${selected.has(u.id) ? "checked" : ""}/><span>${esc(u.name)}</span></label>`
    ).join("") || `<span class="muted">${esc(t("msg.ups_empty"))}</span>`;
    // Nothing ticked means "every configured UPS" on the backend (see feed_ids_for), and
    // the dashboard renders it exactly that way — while this panel showed an empty set of
    // boxes, which reads as the opposite. Say it instead of leaving it to be discovered.
    const hint = tr.querySelector(".h_feedsall");
    if (hint) {
      hint.hidden = !ups.length
        || cell.querySelectorAll(".h_feed:checked").length > 0;
    }
    cell.querySelectorAll(".h_feed").forEach((c) => {
      c.onchange = () => {
        if (hint) {
          hint.hidden = cell.querySelectorAll(".h_feed:checked").length > 0;
        }
        drawConfigTopology();
      };
    });
  });
}

function nextHostId() {
  return newCardId("host", "#hostRows .h_id", currentConfig && currentConfig.hosts);
}

function hostFromRow(tr) {
  const secret = tr.querySelector(".h_token_secret").value;
  return {
    id: tr.querySelector(".h_id").value,
    name: tr.querySelector(".h_name").value.trim(),
    type: tr.querySelector(".h_type").value,
    api_url: tr.querySelector(".h_url").value.trim(),
    method: "api_token",
    token_id: tr.querySelector(".h_token_id").value.trim(),
    token_secret: secret === "" ? SECRET_PLACEHOLDER : secret,
    verify_tls: tr.querySelector(".h_verify").checked,
    this_host: tr.querySelector(".h_this").checked,
    order: Number(tr.querySelector(".h_order").value || 0),
    enabled: tr.querySelector(".h_enabled").checked,
    ups_ids: Array.from(tr.querySelectorAll(".h_feed")).filter((c) => c.checked).map((c) => c.value),
    ups_policy: tr.querySelector(".h_policy").value,
    // Cluster preparation. Sent for PBS entries too (as plain false/defaults): the
    // backend drops unknown fields per type, and omitting them here would silently
    // revert the setting on every save.
    cluster: tr.querySelector(".h_cluster").checked,
    cluster_shutdown_all: tr.querySelector(".h_cluster_shutdown_all").checked,
    cluster_ceph: tr.querySelector(".h_cluster_ceph").checked,
    // The card's own value, not the locked display: with Ceph ticked the box shows the
    // guest stop on regardless (see syncFlags), and saving that would make it stick once
    // Ceph is unticked.
    cluster_guest_stop: (() => {
      const gs = tr.querySelector(".h_cluster_guest_stop");
      return gs.disabled ? gs.dataset.own === "1" : gs.checked;
    })(),
    cluster_ha_disarm: tr.querySelector(".h_cluster_ha_disarm").checked,
    cluster_site: tr.querySelector(".h_site").value.trim(),
    // SSH. Sent for every type, like the cluster fields above: the backend keeps only the
    // fields of the type being saved. The private key is a reference to a key generated
    // on the appliance, a pasted key, or the placeholder for "keep the stored one".
    host: tr.querySelector(".h_ssh_host").value.trim(),
    port: Number(tr.querySelector(".h_ssh_port").value || 22),
    username: tr.querySelector(".h_ssh_user").value.trim(),
    auth: tr.querySelector(".h_ssh_auth").value,
    private_key: tr.querySelector(".h_ssh_keyref").value
      || tr.querySelector(".h_ssh_paste").value.trim()
      || SECRET_PLACEHOLDER,
    public_key: tr.querySelector(".h_ssh_pub").value.trim(),
    password: tr.querySelector(".h_ssh_pw").value === "" ? SECRET_PLACEHOLDER : tr.querySelector(".h_ssh_pw").value,
    host_key: tr.querySelector(".h_ssh_hostkey").value.trim(),
    sudo: tr.querySelector(".h_ssh_sudo").value,
    command_preset: tr.querySelector(".h_ssh_preset").value,
    command: tr.querySelector(".h_ssh_cmd").value.trim(),
  };
}

// Mirror of renderProbe() for the cluster endpoints: one line per call, so a failing
// cluster check shows WHAT answered what instead of only a summary sentence.
function renderClusterProbe(c) {
  const lines = (c.entries || []).map((e) => {
    const st = t("cprobe.st." + e.status, { err: e.error || "" });
    // 30 fits the longest path (/cluster/ha/status/current is 27) plus a gap.
    return e.name.padEnd(30) + st + (e.value ? " = " + e.value : "");
  });
  const head = [];
  if (c.missing_privileges && c.missing_privileges.length) {
    head.push(t("msg.missing_privs", { list: c.missing_privileges.join(", ") }));
  }
  return head.concat(lines).join("\n");
}

// The node name is the one field nothing else validates — it goes verbatim into
// /nodes/<name>/status, so a wrong one passes every check and fails during the outage.
// An empty field is filled in (nothing is lost), a filled-in one only ever gets an offer:
// silently rewriting a name the user typed could shut down a different machine.
function applyNodeCheck(el, msg, n) {
  if (!n || !n.readable || n.match || !n.suggestion) return;
  const input = el.querySelector(".h_name");
  const take = () => {
    input.value = n.suggestion;
    el._updSum();
    drawConfigTopology();
    formChanged(el, input);
  };
  if (!input.value.trim()) {
    take();
    msg.append(" " + t("msg.node_filled", { node: n.suggestion }));
    return;
  }
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn quiet nodefix";
  btn.textContent = t("msg.node_suggest", { node: n.suggestion });
  btn.onclick = () => { take(); btn.remove(); };
  msg.append(btn);
}

// The verdict itself, in the words the overview uses. The sentence is in the test
// message, but a wrong node name reads like just another clause there — and it is the one
// setting that fails only during a real outage.
function applyNodeState(msg, state) {
  if (!NODE_BAD.includes(state)) return;
  msg.insertAdjacentHTML("beforeend", toneHtml("hot", "i-alert", t("nodest." + state), t("tip.node_name")));
}

async function testHost(el) {
  const msg = el.querySelector(".h_msg"), wrap = el.querySelector(".h_diagwrap");
  say(msg, "busy", t("msg.testing"));
  wrap.hidden = true;
  try {
    const r = await api("/api/test/host", "POST", hostFromRow(el));
    if (el.querySelector(".h_type").value === "ssh") {
      // The host key the server presents, when none is confirmed yet or it changed: the
      // operator compares the fingerprint and takes it over with one click.
      const btn = el.querySelector(".h_ssh_hkaccept");
      btn.hidden = !r.host_key_offer;
      btn.dataset.key = r.host_key_offer || "";
      btn.querySelector("span").textContent = t("host.sshHkAccept") + (r.host_key_fingerprint ? " (" + r.host_key_fingerprint + ")" : "");
      if (r.public_key) el.querySelector(".h_ssh_pub").value = r.public_key;
      el._syncSsh();
      formChanged(el);
    }
    sayTested(msg, r.ok, r.message);
    applyNodeState(msg, r.node_state);
    applyNodeCheck(el, msg, r.node_check);
    const c = r.cluster;
    if (c && (c.entries || []).length) {
      showDiag(wrap, renderClusterProbe(c), !r.ok || !c.reachable || !c.is_cluster || c.ha_disarmed
        || (c.missing_privileges || []).length > 0
        || c.entries.some((e) => e.status === "denied" || e.status === "error"));
    }
  } catch (e) { sayTested(msg, false, e.message); }
}

// Which UPS feeds which target, live from the form and without any state.
let formSupply = null;
function drawConfigTopology() {
  const ups = upsMeta();
  const targets = Array.from(document.querySelectorAll("#hostRows .host-cfg")).map((tr) => {
    const own = Array.from(tr.querySelectorAll(".h_feed")).filter((c) => c.checked).map((c) => c.value);
    const type = tr.querySelector(".h_type").value, name = tr.querySelector(".h_name").value.trim();
    // Nothing ticked means "every configured UPS" on the backend (see feed_ids_for).
    const feeds = own.length ? own : ups.map((u) => u.id);
    return { id: tr.querySelector(".h_id").value, name: name && name + (tr.querySelector(".h_this").checked ? " ★" : ""),
      icon: TYPE_ICONS[type] || "i-server", sub: hostTypeLabel(type), feeds,
      policy: feeds.length > 1 ? t(tr.querySelector(".h_policy").value === "any" ? "hosts.policyOr" : "hosts.policyAnd") : "",
      state: tr.querySelector(".h_enabled").checked ? "" : toneHtml("none", "i-pause", t("state.target_inactive")) };
  }).filter((h) => h.name);
  const empty = !ups.length || !targets.length;
  $("topoEmpty").hidden = !empty;
  $("topoEmpty").textContent = t(targets.length ? "msg.ups_empty" : "msg.targets_empty");
  $("topoDiagram").hidden = empty;
  if (!empty) {
    formSupply = formSupply || new Supply($("topoDiagram"));
    formSupply.update({ ups: ups.map((u) => ({ id: u.id, name: u.name, tone: "plain", icon: "i-plug", text: "", vals: "", foot: "" })), targets });
  }
  renderShutdownSequence();
}

// Preview of the order the engine would actually use, live from the form. Mirrors
// AppConfig.ordered_hosts(): sort by (this_host, order, name), then group — hosts
// sharing a stage are commanded at the same time, and "this host" forms the last
// stage on its own. Without this, neither "which number goes first" nor the staged
// behaviour is visible anywhere in the UI.
function renderShutdownSequence() {
  const hosts = Array.from(document.querySelectorAll("#hostRows .host-cfg"))
    .map((tr) => ({
      name: tr.querySelector(".h_name").value.trim(),
      order: Number(tr.querySelector(".h_order").value || 0),
      this_host: tr.querySelector(".h_this").checked,
      enabled: tr.querySelector(".h_enabled").checked,
    }))
    .filter((h) => h.name && h.enabled)
    .sort((a, b) => (a.this_host - b.this_host) || (a.order - b.order)
      || a.name.localeCompare(b.name));
  const stages = [];
  hosts.forEach((h) => {
    const prev = stages[stages.length - 1];
    const same = prev && prev[0].this_host === h.this_host && prev[0].order === h.order;
    if (same) prev.push(h); else stages.push([h]);
  });
  setHtml($("shutdownSeq"), !stages.length ? `<p class="muted">${esc(t("msg.targets_empty"))}</p>`
    : `<ol class="stages">${stages.map((stage, i) => `<li><span class="no">${i + 1}</span><b>${
      stage.map((h) => esc(h.name) + (h.this_host ? " ★" : "")).join(" + ")}</b>${
      stage[0].this_host ? `<span class="muted">${esc(t("lbl.seq_last"))}</span>`
        : stage.length > 1 ? `<span class="muted">${esc(t("course.together"))}</span>` : ""}</li>`).join("")}</ol>
      <p class="under">${esc(t("msg.seq_help"))} ${esc(t("msg.seq_unsaved"))}</p>`);
}

// ===== notifications =======================================================
// One page per webhook, mirroring the UPS pages: several targets can be configured and
// each is tested on its own.
function nextWebhookId() {
  return newCardId("webhook", "#webhookList .w_id",
                   currentConfig && (currentConfig.notifications || {}).webhooks);
}

function renderWebhooks(list) {
  $("webhookList").replaceChildren();
  list.forEach((w) => addWebhookCard(w));
}

// Mark every channel whose last delivery failed, from the current snapshot. Called after
// rendering and with every status, so the note tracks reality while the page stays open:
// a target that breaks is marked, one that recovered is no longer accused.
function updateDelivery() {
  [["webhooks", "webhookList", "w"], ["email", "emailList", "m"]].forEach(([key, list, p]) => {
    const seen = (lastStatus && lastStatus[key]) || [];
    document.querySelectorAll(`#${list} .ups-cfg`).forEach((card) => {
      const state = seen.find((x) => x.id === card.querySelector(`.${p}_id`).value);
      const failed = state && state.last_delivery_ok === false;
      const note = card.querySelector(`.${p}_deliv`);
      note.hidden = !failed;
      note.querySelector("span").textContent = failed ? t("warn.last_failed", { err: state.last_delivery_error || "?" }) : "";
    });
  });
}

// The two selection fields every channel has.
const channelSelection = (p, c) => sectionHtml("i-bell", t("sec.selection"),
  fld(p + "_min_severity", sel(p + "_min_severity", WEBHOOK_LEVELS, c.min_severity || "warning"), { label: "lbl.min_severity", hint: "min_severity" })
  + fld(p + "_config_hints", chk(p + "_config_hints", c.config_hints !== false), { label: "lbl.config_hints", hint: "config_hints" })
  + `<p class="under">${esc(t("hint.test_message"))}</p>`);

function addWebhookCard(w) {
  w = w || {};
  const id = w.id || nextWebhookId();
  const div = entryElement("webhook:" + id, "ups-cfg");
  // Stored as a mapping, edited as "Name: Value" lines. The textarea sends its raw text
  // back and config.parse_extra_headers() does the parsing, so there is exactly one place
  // that decides what a valid header is — and the server stays robust against a stale
  // cached app.js, like every other field here.
  const extraLines = Object.entries(w.extra_headers || {})
    .map(([k, v]) => `${k}: ${v}`).join("\n");
  const format = w.format || "json";
  div.innerHTML = entryHead("w", id, t("btn.w_test"))
    + noteHtml("hot", "", "w_deliv", true)
    + sectionHtml("i-link", t("sec.channel"),
      fld("w_enabled", chk("w_enabled", w.enabled), { label: "lbl.m_enabled" })
      + fld("w_name", inp("w_name", w.name, "mid", { placeholder: id }), { label: "cfg.name", hint: "channel_name" })
      + fld("w_url", inp("w_url", w.url, "long", { placeholder: "https://…" }), { label: "notif.url", variant: format }))
    + channelSelection("w", w)
    + sectionHtml("i-doc", t("sec.content"),
      fld("w_format", sel("w_format", WEBHOOK_FORMATS, format), { label: "notif.format", variant: format })
      + `<div class="w_custom" hidden>`
      + fld("w_content_type", inp("w_content_type", w.content_type || "application/json"), { label: "notif.contentType" })
      + fld("w_template", `<textarea class="w_template" rows="6" spellcheck="false">${esc(w.template || "")}</textarea>`, { wide: true })
      + lineHtml({ label: t("lbl.placeholders"), html: `<code class="code-out">${esc(t("msg.placeholders"))}</code>` })
      + "</div>")
    + sectionHtml("i-key", t("sec.auth"),
      fld("w_auth_name", inp("w_auth_name", w.auth_header_name, "mid", { placeholder: "Authorization", autocomplete: "off" }), { label: "notif.authName" })
      + fld("w_auth_value", secret("w_auth_value", w.auth_header_value), { label: "notif.authValue" })
      + fld("w_extra_headers", `<textarea class="w_extra_headers" rows="3" spellcheck="false" placeholder="OCS-APIRequest: true">${esc(extraLines)}</textarea>`,
        { wide: true, under: remark("hot", esc(t("warn.w_extra_headers"))) }));
  const q = (s) => div.querySelector(s);
  const stored = isStored(currentConfig && (currentConfig.notifications || {}).webhooks, id);
  const showHelp = () => {
    const fmt = q(".w_format").value;
    setHint(q(".w_format").closest(".field"), "w_format", fmt);
    setHint(q(".w_url").closest(".field"), "w_url", fmt);
    q(".w_custom").hidden = fmt !== "custom";
  };
  const updSum = () => {
    q(".w_sum_name").textContent = q(".w_name").value.trim() || (stored ? id : t("nav.new_channel"));
    q(".w_sum_sub").textContent = [t("opt.kind_webhook"), q(".w_enabled").checked ? "" : t("nav.inactive")].filter(Boolean).join(" · ");
  };
  q(".w_format").onchange = showHelp;
  q(".w_name").oninput = updSum;
  q(".w_enabled").onchange = updSum;
  q(".w_test").onclick = () => testWebhook(div);
  q(".w_del").onclick = () => removeEntry(div, "notify", q(".w_sum_name").textContent, stored);
  $("webhookList").appendChild(div);
  showHelp();
  updSum();
  return div;
}

function webhookFromCard(div) {
  const q = (s) => div.querySelector(s);
  const av = q(".w_auth_value").value;
  return {
    id: q(".w_id").value,
    name: q(".w_name").value.trim(),
    enabled: q(".w_enabled").checked,
    url: q(".w_url").value.trim(),
    format: q(".w_format").value,
    min_severity: q(".w_min_severity").value,
    config_hints: q(".w_config_hints").checked,
    template: q(".w_template").value,
    content_type: q(".w_content_type").value.trim() || "application/json",
    auth_header_name: q(".w_auth_name").value.trim(),
    // Empty means "unchanged" — same convention as every other secret in this UI.
    auth_header_value: av === "" ? SECRET_PLACEHOLDER : av,
    // Raw text on purpose (see addWebhookCard): the server parses it.
    extra_headers: q(".w_extra_headers").value,
  };
}

// A card survives on a URL *or* a name. Requiring the URL made a disabled, half-prepared
// entry impossible to save at all (#35): the card was dropped here, so incompleteCards()
// had to refuse the save to stop it vanishing in silence, and the way out was to invent a
// URL for a webhook that was switched off anyway. A name is enough to mean "keep this" —
// notify() sends nothing without a URL (see notify.py: `h.enabled and h.url`), so an
// unfinished draft costs nothing. With neither, the card carries no information at all and
// is still discarded.
function currentWebhookList() {
  return Array.from(document.querySelectorAll("#webhookList .ups-cfg"))
    .map(webhookFromCard).filter((w) => w.url || w.name);
}

async function testWebhook(div) {
  const msg = div.querySelector(".w_msg");
  say(msg, "busy", t("msg.testing"));
  try {
    // Sends with the values entered here, saved or not — and regardless of the level
    // filter, because the user asked for this one explicitly.
    const r = await api("/api/test/webhook", "POST", webhookFromCard(div));
    sayTested(msg, r.ok, r.message, r.ok ? "res.sent_at" : "res.checked_at");
  } catch (e) { sayTested(msg, false, e.message); }
}

function buildConfig() {
  const hosts = Array.from(document.querySelectorAll("#hostRows .host-cfg"))
    .map(hostFromRow).filter((h) => h.name);
  return {
    dry_run: getChk("s_dry_run"),
    configured: true,
    ntp_server: getVal("ntp_server").trim(),
    timezone: getVal("tz_timezone").trim(),
    selftest_enabled: getChk("selftest_enabled"),
    selftest_hour: getNum("selftest_hour") ?? 9,
    // Must be sent: the server rebuilds the config from this payload alone, so a missing
    // field would silently fall back to its default on every save.
    selftest_interval_min: getNum("selftest_interval_min") ?? 1440,
    selftest_log_ok: getChk("selftest_log_ok"),
    update_check: getChk("update_check"),
    ups: currentUpsList(),
    hosts,
    thresholds: {
      on_battery_seconds: getNum("th_on_battery_seconds"),
      runtime_below_minutes: getNum("th_runtime_below_minutes"),
      charge_below_percent: getNum("th_charge_below_percent"),
      on_battery_low: getChk("th_on_battery_low"),
      poll_interval_normal_s: getNum("th_poll_interval_normal_s") || 30,
      poll_interval_battery_s: getNum("th_poll_interval_battery_s") || 8,
      unreachable_alarm_after_polls:
        getNum("th_unreachable_alarm_after_polls")
        || currentConfig.thresholds.unreachable_alarm_after_polls,
      host_shutdown_timeout_s: getNum("th_host_shutdown_timeout_s") || 60,
      comm_loss_shutdown_after_min: getNum("th_comm_loss_shutdown_after_min"),
      // An empty field means "never" (manual reset only) — null, which is what the
      // backend reads as off. 0 is a valid value: re-arm on the first mains poll.
      rearm_after_mains_min: getNum("th_rearm_after_mains_min"),
      keep_shutdown_on_comm_loss: getChk("th_keep_shutdown_on_comm_loss"),
      cluster_prep_timeout_s: getNum("th_cluster_prep_timeout_s") || 60,
      cluster_abort_on_prep_failure: getChk("th_cluster_abort_on_prep_failure"),
      cluster_guest_shutdown_timeout_s:
        getNum("th_cluster_guest_shutdown_timeout_s") || 300,
      // Empty means "never force" — null, which is what the backend reads as off.
      cluster_guest_force_after_s: getNum("th_cluster_guest_force_after_s"),
    },
    appliance: {
      self_vmid: applianceChoice().vmid,
      self_node: applianceChoice().node,
      self_external: applianceChoice().external,
    },
    notifications: { webhooks: currentWebhookList(),
                     email: currentEmailList() },
    history: {
      enabled: getChk("hist_enabled"),
      retention_days: getNum("hist_retention_days") || 90,
    },
  };
}

// Entries that would be saved in a state that cannot work: [entry, message, field].
//
// Two kinds. The first is what buildConfig() would silently DROP: its filters discard
// anything missing its one identifying field, and they used to do it in silence — fill in a
// host's URL, token id and token secret, forget the node name, press Save, "Saved ✓", and
// the card is gone (secret included) as soon as loadConfig() re-renders.
//
// The second is what it would happily KEEP although the shutdown can never reach it: a
// host without an API URL or without a token id is stored, looks complete on the
// dashboard, and only fails — at the next self-test if one runs, otherwise during the
// outage. That is the whole failure mode this appliance exists to prevent, so it is
// refused at the one moment the operator is looking at the field.
//
// The SECOND kind applies to enabled entries only. A disabled entry shuts nothing down —
// ordered_hosts() skips it — so none of its fields can fail during an outage, and
// demanding them would leave an installation upgrading from 4.0.0 (which stored such
// entries quite happily) unable to save anything at all until it had filled in a host it
// deliberately switched off. The FIRST kind still applies to every entry: a nameless one
// is discarded on save whether it is enabled or not, and losing a stored API token is
// not something a checkbox should license.
function incompleteCards() {
  const bad = [];
  const report = (el, key, cls) => bad.push([el, t("err." + key), el.querySelector("." + cls)]);
  // Ids already on disk. An empty secret field means "unchanged" for those, so only a card
  // the backend has never seen can be judged on it — see hostFromRow(), which sends the
  // placeholder for an empty field, and main._reconcile_secret(), which resolves that to
  // the stored value or, for an unknown id, to "".
  // The same goes for an entry of another type now: the backend drops the old secret.
  const stored = new Set((currentConfig.hosts || []).filter((h) => h.id).map((h) => h.id + "/" + h.type));
  document.querySelectorAll("#hostRows .host-cfg").forEach((el) => {
    const q = (c) => el.querySelector(c), text = (c) => q(c).value.trim();
    const isNew = !stored.has(q(".h_id").value + "/" + q(".h_type").value);
    if (!text(".h_name")) { report(el, "h_name", "h_name"); return; }
    if (!q(".h_enabled").checked) return;
    if (q(".h_type").value === "ssh") {
      // The same rule as below, in SSH terms: everything SshHostConfig.missing_settings()
      // would report — an entry missing any of it sends nothing during the outage.
      const hasKey = q(".h_ssh_haskey").value || q(".h_ssh_keyref").value || text(".h_ssh_paste");
      const hasPw = (!isNew && q(".h_ssh_pw").placeholder) || q(".h_ssh_pw").value;
      const auth = q(".h_ssh_auth").value;
      if (!text(".h_ssh_host")) report(el, "h_ssh_host", "h_ssh_host");
      else if (!text(".h_ssh_user")) report(el, "h_ssh_user", "h_ssh_user");
      else if (auth === "key" && !hasKey) report(el, "h_ssh_key", "h_ssh_gen");
      else if ((auth === "password" || q(".h_ssh_sudo").value === "password") && !hasPw) report(el, "h_ssh_pw", "h_ssh_pw");
      else if (!sshRemoteCommand(q(".h_ssh_preset").value, q(".h_ssh_cmd").value, "none")) report(el, "h_ssh_cmd", "h_ssh_cmd");
      else if (!q(".h_ssh_hostkey").value.trim()) report(el, "h_ssh_hostkey", "h_ssh_hkstate");
      return;
    }
    if (!text(".h_url")) report(el, "h_url", "h_url");
    else if (!text(".h_token_id")) report(el, "h_token_id", "h_token_id");
    // The same class as the two above: a new host saved without a secret is stored with an
    // empty one, looks complete on the dashboard and answers 401 — during the outage,
    // because the node check reads that as "could not verify" and the self-test may be a
    // day away.
    else if (isNew && !q(".h_token_secret").value) report(el, "h_token_secret", "h_token_secret");
  });
  document.querySelectorAll("#upsList .ups-cfg").forEach((el) => {
    const u = upsFromCard(el);
    // First kind: currentUpsList() drops a card with neither, so it would vanish on save.
    if (!u.host && !u.name) report(el, "u_empty", "u_host");
    // Second kind, the same class as the host fields above: what the card is missing here
    // is not cosmetic but what makes it pollable at all. UpsBase.configured stays false
    // without it, poll() answers "not configured", and the device is then permanently
    // unreachable — which is an alarm AND, being fail safe, a standing refusal to shut
    // down every host this UPS feeds. Silent until an outage, exactly like the host ones.
    else if (!u.host) report(el, "u_host", "u_host");
    else if (u.type === "nut" && !u.ups_name) report(el, "u_ups_name", "u_ups_name");
  });
  // Enabled channels only, like the second kind above. One that is switched on but has
  // nowhere to send to looks configured, sends nothing, and says so only once an event
  // should have gone out. A DISABLED one is a draft — named while the chat system's URL is
  // still being fetched — and is kept on its name alone, so there is no reason to stand
  // between the operator and the save button. Without a name it would be dropped, which is
  // refused as soon as anything else has been filled in.
  document.querySelectorAll("#webhookList .ups-cfg").forEach((el) => {
    const w = webhookFromCard(el);
    if (w.url) return;
    if (w.enabled) report(el, "w_url", "w_url");
    else if (!w.name && (w.template || w.auth_header_name || w.extra_headers.trim() || el.querySelector(".w_auth_value").value)) {
      report(el, "w_empty", "w_name");
    }
  });
  document.querySelectorAll("#emailList .ups-cfg").forEach((el) => {
    const m = emailFromCard(el);
    if (m.enabled) {
      if (!m.host) report(el, "m_host", "m_host");
      else if (!m.sender) report(el, "m_sender", "m_sender");
      else if (!m.recipients.trim()) report(el, "m_to", "m_to");
    } else if (!m.host && !m.name && (m.sender || m.recipients.trim() || m.username || el.querySelector(".m_pass").value)) {
      report(el, "m_empty", "m_name");
    }
  });
  return bad;
}

document.addEventListener("DOMContentLoaded", () => boot().catch((e) => {
  show("login");
  say($("loginErr"), "bad", t("err.prefix") + e.message);
}));
