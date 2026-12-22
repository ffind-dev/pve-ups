"use strict";
// Settings: the list on the left, one page per entry, the save bar with everything that is
// checked before saving, and the page "System". The entries themselves (fields, texts,
// what depends on what) are in app.js and email.js.
//
// The document is the state of the form: every entry stays in it and is only shown or
// hidden, so buildConfig() always reads the complete configuration.
// Copyright 2026 Florian Finder

const entries = () => Array.from(document.querySelectorAll("#setMain .entry"));
const entryOf = (page) => entries().find((e) => e.dataset.page === page);
const groupOf = (page) => {
  const kind = page.split(":")[0];
  return kind === "webhook" || kind === "email" ? "notify" : kind;
};

// ===== one page at a time ===================================================
let currentPage = "";

function showPage(page = currentPage, focus = null) {
  if (!page) page = (entries().find((e) => e.dataset.page.startsWith("ups:")) || {dataset: {page: "ups"}}).dataset.page;
  if (!entryOf(page)) page = groupOf(page);
  const changed = page !== currentPage;
  currentPage = page;
  closePop();
  entries().forEach((e) => { e.hidden = e.dataset.page !== page; });
  $("setNav").classList.remove("open");
  renderNav();
  if (changed && !focus) window.scrollTo(0, 0);
  if (focus) {
    focus.scrollIntoView({ block: "center" });
    focus.focus({ preventScroll: true });
  }
}

// From anywhere: "ups:<id>", "target:<id>", "triggers", … and optionally one field on it.
async function openSettings(page, fieldId) {
  await openView("settings");
  if (!$("settings").hidden) showPage(page, fieldId ? $(fieldId) : null);
}

const entryTitle = (e) => {
  const name = e.querySelector(".u_sum_name, .h_sum_name, .w_sum_name, .m_sum_name");
  return (name || e.querySelector("h1")).textContent.trim();
};

// What is known to be wrong with a stored entry, from the last status.
function entryTrouble(page) {
  if (!lastStatus) return false;
  const [kind, id] = [page.split(":")[0], page.slice(page.indexOf(":") + 1)];
  if (kind === "ups") return (lastStatus.ups || []).some((u) => u.id === id && !!u.incomplete);
  if (kind === "target") {
    return (lastStatus.hosts || []).some((h) => h.id === id
      && (h.incomplete || (h.stale_ups_ids || []).length > 0 || targetHints(h).length > 0));
  }
  const list = kind === "webhook" ? lastStatus.webhooks : kind === "email" ? lastStatus.email : null;
  return (list || []).some((c) => c.id === id && c.last_delivery_ok === false);
}

function navItem(page, icon, text, o = {}) {
  const flags = (o.error ? `<span class="tone t-crit">${svgIcon("i-stop")}<span class="visually-hidden">${esc(t("nav.state_error"))}</span></span>`
    : o.warn ? `<span class="tone t-hot">${svgIcon("i-alert")}<span class="visually-hidden">${esc(t("nav.state_warn"))}</span></span>` : "")
    + (o.changed ? '<span class="changed-dot"></span>' : "");
  return `<button type="button" class="${o.cls || "item"}${o.tone ? " t-" + o.tone : ""}${o.off ? " off" : ""}" ${
    o.add ? `data-add="${o.add}"` : `data-page="${esc(page)}"`}${!o.add && page === currentPage ? ' aria-current="page"' : ""}>${
    svgIcon(icon)}<span class="txt">${esc(text)}</span>${flags ? `<span class="flag">${flags}</span>` : ""}</button>`;
}

function renderNav() {
  const changed = changedPages(), bad = new Set(problems.map(([e]) => e.dataset.page));
  const mark = (page) => ({ changed: changed.has(page), error: bad.has(page), warn: entryTrouble(page) });
  const group = (page, icon, text) => navItem(page, icon, text, { cls: "group", ...mark(page) });
  const of = (kind) => entries().filter((e) => e.dataset.page.startsWith(kind + ":"));
  const upsState = (id) => {
    const u = ((lastStatus && lastStatus.ups) || []).find((x) => x.id === id);
    return u ? upsLook(u) : { icon: "i-batt" };
  };
  const out = [group("ups", "i-batt", t("nav.ups"))];
  of("ups").forEach((e) => {
    const look = upsState(e.querySelector(".u_id").value);
    out.push(navItem(e.dataset.page, look.icon, entryTitle(e), { tone: look.tone, ...mark(e.dataset.page) }));
  });
  out.push(navItem("", "i-plus", t("btn.add_ups"), { add: "ups" }), group("target", "i-server", t("nav.targets")));
  of("target").forEach((e) => out.push(navItem(e.dataset.page, TYPE_ICONS[e.querySelector(".h_type").value] || "i-server",
    entryTitle(e), { off: !e.querySelector(".h_enabled").checked, ...mark(e.dataset.page) })));
  out.push(navItem("", "i-plus", t("btn.add_target"), { add: "target" }), group("triggers", "i-power", t("nav.triggers")),
    group("notify", "i-bell", t("notif.title")));
  [["webhook", "i-chat", ".w_enabled"], ["email", "i-mail", ".m_enabled"]].forEach(([kind, icon, on]) =>
    of(kind).forEach((e) => out.push(navItem(e.dataset.page, icon, entryTitle(e),
      { off: !e.querySelector(on).checked, ...mark(e.dataset.page) }))));
  out.push(navItem("", "i-plus", t("btn.add_channel"), { add: "channel" }), group("system", "i-set", t("nav.system")));
  setHtml($("setNav"), out.join(""));
  // The symbol in the head of an entry is the one it has in the list.
  entries().forEach((e) => {
    const icon = e.querySelector(".e-icon");
    if (!icon) return;
    const kind = e.dataset.page.split(":")[0];
    const look = kind === "ups" ? upsState(e.querySelector(".u_id").value)
      : { icon: kind === "target" ? TYPE_ICONS[e.querySelector(".h_type").value] || "i-server" : kind === "webhook" ? "i-chat" : "i-mail" };
    setTone(icon, look.tone);
    setHtml(icon, svgIcon(look.icon, "lg"));
  });
  renderGroupLists();
}

$("setNav").onclick = (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  // On a phone only the current page is shown; tapping it opens the whole list.
  if (isPhone() && !$("setNav").classList.contains("open")) { $("setNav").classList.add("open"); return; }
  if (btn.dataset.add) addEntry(btn.dataset.add); else showPage(btn.dataset.page);
};

const ADD = {
  ups: () => { const e = addUpsCard({}); renderHostUpsCheckboxes(); drawConfigTopology(); syncInherited(); return e; },
  target: () => { const e = addHostRow({}, true); renderHostUpsCheckboxes(); drawConfigTopology(); return e; },
  webhook: () => addWebhookCard({}),
  email: () => addEmailCard({}),
};
function addEntry(kind) {
  // Webhook or e-mail is chosen on the page of the group, because it stays fixed.
  if (kind === "channel") { showPage("notify"); $("addWebhookBtn").focus(); return; }
  const e = ADD[kind]();
  setLimits(e);
  showPage(e.dataset.page, e.querySelector(".u_name, .h_type, .w_name, .m_name"));
  formChanged();
}
[["addUpsBtn", "ups"], ["addHostBtn", "target"], ["addWebhookBtn", "webhook"], ["addEmailBtn", "email"]]
  .forEach(([id, kind]) => { $(id).onclick = () => addEntry(kind); });

// The pages of the groups: what there is, with a way to each entry.
function renderGroupLists() {
  const line = (e, icon, cells) => `<button type="button" class="line" data-page="${esc(e.dataset.page)}">${svgIcon(icon)}<b>${
    esc(entryTitle(e))}</b>${cells.map((c) => `<span class="muted">${esc(c)}</span>`).join("")}</button>`;
  const list = (box, kinds, empty) => {
    const rows = entries().filter((e) => kinds.includes(e.dataset.page.split(":")[0]) && e.dataset.page.includes(":"));
    setHtml(box, rows.length ? rows.map((e) => {
      const kind = e.dataset.page.split(":")[0];
      const sub = e.querySelector(".u_sum_sub, .w_sum_sub, .m_sum_sub").textContent;
      return line(e, kind === "ups" ? "i-batt" : kind === "webhook" ? "i-chat" : "i-mail", [sub]);
    }).join("") : `<p class="empty-box">${esc(t(empty))}</p>`);
  };
  list($("upsOverview"), ["ups"], "msg.ups_empty");
  list($("notifyOverview"), ["webhook", "email"], "msg.channels_empty");
}
$("setMain").addEventListener("click", (e) => {
  const btn = e.target.closest("button.line");
  if (btn) showPage(btn.dataset.page);
});

// ===== what has changed =====================================================
// Compared with the form as it was drawn from the stored configuration, not with the
// configuration itself: a value the form writes differently is not a change of the user's.
let formBase = null;             // page -> {path: value}, null while no form is loaded
const fieldBase = new WeakMap(); // control -> its value then
const controls = (root) => Array.from(root.querySelectorAll("input, select, textarea"))
  .filter((c) => c.type !== "hidden" && c.type !== "file" && !c.readOnly && !c.closest("#pwForm"));
const valueOf = (c) => c.type === "checkbox" ? c.checked : c.value;

function leaves(value, path, out) {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    Object.entries(value).forEach(([k, v]) => leaves(v, path ? path + "." + k : k, out));
  } else out[path] = JSON.stringify(value);
  return out;
}

function formState() {
  const out = {};
  const put = (list, kind, read) => document.querySelectorAll(list).forEach((el) => {
    const data = leaves(read(el), "", {});
    delete data.public_key;   // follows from the private key
    out[`${kind}:${JSON.parse(data.id)}`] = data;
  });
  put("#upsList .ups-cfg", "ups", upsFromCard);
  put("#hostRows .host-cfg", "target", hostFromRow);
  put("#webhookList .ups-cfg", "webhook", webhookFromCard);
  put("#emailList .ups-cfg", "email", emailFromCard);
  const { ups, hosts, notifications, dry_run, thresholds, appliance, ...system } = buildConfig();
  out.triggers = leaves({ dry_run, thresholds, appliance: JSON.stringify(appliance) }, "", {});
  out.system = leaves(system, "", {});
  return out;
}

let changes = {};   // page -> number of changed values; an added or removed entry counts once
function countChanges() {
  changes = {};
  if (!formBase) return;
  const now = formState();
  new Set([...Object.keys(formBase), ...Object.keys(now)]).forEach((page) => {
    const a = formBase[page], b = now[page];
    const n = !a || !b ? 1 : Object.keys({ ...a, ...b }).filter((k) => a[k] !== b[k]).length;
    if (n) changes[page] = n;
  });
}
const changedPages = () => new Set(Object.keys(changes));
const changeCount = () => Object.values(changes).reduce((a, b) => a + b, 0);
const settingsDirty = () => changeCount() > 0;
function forgetChanges() { formBase = null; changes = {}; }

// Closing or reloading the page would lose them without a word.
window.addEventListener("beforeunload", (e) => { if (settingsDirty()) e.preventDefault(); });

function setFormBase() {
  formBase = formState();
  controls($("setMain")).forEach((c) => fieldBase.set(c, valueOf(c)));
  document.querySelectorAll("#setMain .field.changed").forEach((f) => f.classList.remove("changed"));
  problems = [];
  countChanges();
  drawSaveBar();
}

// After every edit, also one the page made itself (a generated key, an accepted name).
function formChanged(entry = null, input = null) {
  if (!formBase) return;
  if (input) {
    const row = input.closest(".field");
    if (row) row.classList.toggle("changed", controls(row).some((c) => fieldBase.has(c) && fieldBase.get(c) !== valueOf(c)));
  }
  // A test result describes the values it was made with.
  const result = entry && entry.querySelector(":scope > .result");
  if (result && !result.hidden && result.dataset.state !== "busy" && !result.classList.contains("old")) {
    result.classList.add("old");
    const when = result.querySelector(".when");
    if (when) when.textContent = t("res.outdated");
  }
  countChanges();
  syncWarnings();
  // Once saving was refused, the marks follow the corrections.
  if (problems.length) markProblems(findProblems());
  if ($("saveMsg").dataset.state !== "busy" && !problems.length) say($("saveMsg"), "ok", "");
  renderNav();
  drawSaveBar();
}

["input", "change"].forEach((type) => $("setMain").addEventListener(type, (e) => {
  const c = e.target;
  if (c.type === "file" || c.closest("#pwForm")) return;
  formChanged(c.closest(".entry"), c);
}));

// ===== checks before saving =================================================
// The ranges the backend accepts. It would replace anything outside by its default and
// only the log would say so. tests/test_ui_limits.py compares them with config.py.
const LIMITS = {
  u_port: [1, 65535], u_timeout: [0.5, null], u_retries: [0, 10], u_nominal_w: [1, 100000], u_poff_delay: [60, 3600],
  o_obs: [1, 86400], o_rbm: [1, 1440], o_cbp: [0, 100], o_clm: [1, 1440],
  h_ssh_port: [1, 65535], m_port: [1, 65535],
  th_on_battery_seconds: [1, 86400], th_runtime_below_minutes: [1, 1440], th_charge_below_percent: [0, 100],
  th_comm_loss_shutdown_after_min: [1, 1440], th_unreachable_alarm_after_polls: [1, 1000],
  th_poll_interval_normal_s: [1, 3600], th_poll_interval_battery_s: [1, 300],
  th_host_shutdown_timeout_s: [1, 900], th_rearm_after_mains_min: [0, 1440],
  th_cluster_prep_timeout_s: [5, 1800], th_cluster_guest_shutdown_timeout_s: [5, 3600],
  th_cluster_guest_force_after_s: [1, 3600], selftest_hour: [0, 23], hist_retention_days: [1, 365],
};
const APCUPSD_TIMEOUT_MAX = 60;
// Fields where empty is a value of its own (off, never, inherited).
const MAY_BE_EMPTY = ["u_nominal_w", "o_obs", "o_rbm", "o_cbp", "o_clm", "th_on_battery_seconds", "th_runtime_below_minutes",
  "th_charge_below_percent", "th_comm_loss_shutdown_after_min", "th_rearm_after_mains_min", "th_cluster_guest_force_after_s"];
const FRACTIONS = ["u_timeout"];
const limitName = (c) => c.id && LIMITS[c.id] ? c.id : Object.keys(LIMITS).find((k) => c.classList.contains(k));

function setLimits(root) {
  root.querySelectorAll('input[type="number"]').forEach((c) => {
    const [min, max] = LIMITS[limitName(c)] || [];
    if (min !== undefined) c.min = min;
    if (max) c.max = max;
  });
}
setLimits($("setMain"));

function rangeError(c) {
  const name = limitName(c);
  if (!name) return "";
  let [min, max] = LIMITS[name];
  if (name === "u_timeout" && c.closest(".entry").querySelector(".u_type").value === "apcupsd") max = APCUPSD_TIMEOUT_MAX;
  // A number field with something unreadable in it reports an empty value.
  const unreadable = c.validity.badInput;
  if (c.value.trim() === "" && !unreadable) return "";
  const v = Number(c.value);
  if (!unreadable && Number.isFinite(v) && v >= min && (max === null || v <= max)) {
    return FRACTIONS.includes(name) || Number.isInteger(v) ? "" : t("err.integer");
  }
  return max === null ? t("err.min", { min: numText(min) })
    : t(MAY_BE_EMPTY.includes(name) ? "err.range_or_empty" : "err.range", { min: numText(min), max: numText(max) });
}

// Shown on its page: fields of another type or behind an unticked option do not apply.
function applies(c) {
  for (let e = c; e && !e.classList.contains("entry"); e = e.parentElement) if (e.hidden) return false;
  return true;
}

let problems = [];   // [entry, message, field] of the last refused save
const findProblems = () => [...incompleteCards(),
  ...controls($("setMain")).filter(applies).map((c) => [c.closest(".entry"), rangeError(c), c]).filter(([, text]) => text)];

function markProblems(found) {
  problems.forEach(([, , field]) => fieldMsg(field, ""));
  problems = found;
  problems.forEach(([, text, field]) => fieldMsg(field, text));
}

function drawSaveBar() {
  const n = changeCount(), bad = problems.length;
  $("saveCount").hidden = !n && !bad;
  setTone($("saveCount"), bad ? "crit" : "info");
  setHtml($("saveCount"), bad ? svgIcon("i-stop") + esc(t(bad === 1 ? "savebar.errors_one" : "savebar.errors_many", { n: bad }))
    : svgIcon("i-pencil") + esc(t(n === 1 ? "savebar.changes_one" : "savebar.changes_many", { n })));
  $("discardBtn").hidden = !n;
  document.body.classList.toggle("unsaved", n > 0);
}

async function saveConfig() {
  markProblems(findProblems());
  drawSaveBar();
  if (problems.length) {
    const [entry, text, field] = problems[0];
    showPage(entry.dataset.page, field);
    say($("saveMsg"), "bad", `${entryTitle(entry)}: ${text}`);
    return;
  }
  say($("saveMsg"), "busy", t("savebar.saving"));
  $("saveBtn").disabled = true;
  try {
    // Unsaved changes may have been open for a while. If another browser saved in the
    // meantime, this configuration would silently replace that one.
    if (JSON.stringify(await api("/api/config")) !== JSON.stringify(currentConfig) && !confirm(t("savebar.foreign"))) {
      say($("saveMsg"), "", "");
      return;
    }
    currentConfig = await api("/api/config", "POST", buildConfig());
    await loadConfig();
    showPage();
    say($("saveMsg"), "ok", t("savebar.saved"));
    refreshStatus();
  } catch (e) {
    say($("saveMsg"), "bad", t("savebar.failed", { err: e.message }));
  } finally { $("saveBtn").disabled = false; }
}
$("saveBtn").onclick = saveConfig;
$("discardBtn").onclick = async () => {
  if (!confirm(t("savebar.confirm_discard"))) return;
  try {
    await loadConfig();
    say($("saveMsg"), "", "");
    showPage();
  } catch (e) { say($("saveMsg"), "bad", e.message); }
};

// ===== drawing the stored configuration =====================================
async function loadConfig() {
  currentConfig = await api("/api/config");
  const c = currentConfig;
  formBase = null;
  pickBeforeSites = null;
  setChk("s_dry_run", c.dry_run);

  renderUps(c.ups || []);
  renderHosts(c.hosts || []);
  renderHostUpsCheckboxes();

  // Named th, not t: t() is the i18n lookup, and a const named t here shadows it
  // for the whole function body (temporal dead zone, so above this line too).
  const th = c.thresholds;
  setVal("th_on_battery_seconds", th.on_battery_seconds);
  setVal("th_runtime_below_minutes", th.runtime_below_minutes);
  setVal("th_charge_below_percent", th.charge_below_percent);
  setChk("th_on_battery_low", th.on_battery_low);
  setVal("th_poll_interval_normal_s", th.poll_interval_normal_s);
  setVal("th_poll_interval_battery_s", th.poll_interval_battery_s);
  setVal("th_host_shutdown_timeout_s", th.host_shutdown_timeout_s);
  setVal("th_unreachable_alarm_after_polls", th.unreachable_alarm_after_polls);
  setVal("th_comm_loss_shutdown_after_min", th.comm_loss_shutdown_after_min);
  setVal("th_rearm_after_mains_min", th.rearm_after_mains_min);
  setChk("th_keep_shutdown_on_comm_loss", th.keep_shutdown_on_comm_loss);
  setVal("th_cluster_prep_timeout_s", th.cluster_prep_timeout_s);
  setChk("th_cluster_abort_on_prep_failure", th.cluster_abort_on_prep_failure);
  setVal("th_cluster_guest_shutdown_timeout_s", th.cluster_guest_shutdown_timeout_s);
  setVal("th_cluster_guest_force_after_s", th.cluster_guest_force_after_s);
  const ap = c.appliance || {};
  applianceStored = { vmid: ap.self_vmid ?? null, node: ap.self_node || "",
                      external: !!ap.self_external };
  // Rendered from the stored value alone: the list needs a reachable cluster, and a
  // settings page that cannot open without one would be worse than a single entry saying
  // what is currently selected. "Reload" fetches the rest.
  renderApplianceGuests($("ap_self_pick"), applianceGuests, applianceStored);
  // After the cards AND the appliance list: the sites may pin the choice that was just
  // rendered from the stored value.
  syncSites();
  updateUnreachableHint();
  updateClusterBudgetHint();
  syncClusterThresholds();
  onApplianceChange();

  setVal("ntp_server", c.ntp_server);
  setTimezone(c.timezone);
  setChk("selftest_enabled", c.selftest_enabled);
  setVal("selftest_hour", c.selftest_hour);
  setVal("selftest_interval_min", c.selftest_interval_min);
  // A config written before this field existed has no value for it; the backend default is
  // "on", so treat an absent one as on rather than letting the checkbox render unticked and
  // then save that back as an opt-out the user never made.
  setChk("selftest_log_ok", c.selftest_log_ok !== false);
  setChk("update_check", !!c.update_check);
  const hc = c.history || {};
  setChk("hist_enabled", hc.enabled !== false);
  setVal("hist_retention_days", hc.retention_days || 90);
  refreshHistoryInfo();

  renderWebhooks(c.notifications.webhooks || []);
  renderEmails(c.notifications.email || []);
  updateDelivery();

  setLimits($("setMain"));
  drawConfigTopology();
  syncWarnings();
  setFormBase();
  renderNav();
  refreshUpdateStatus();
}

// Warnings that depend on what is filled in. Whatever can keep a shutdown from happening
// is always in view, never only while a field has the focus.
function syncWarnings() {
  const show = (id, on) => { $(id).hidden = !on; };
  const empty = (id) => $(id).value.trim() === "";
  const noTrigger = empty("th_on_battery_seconds") && empty("th_runtime_below_minutes")
    && empty("th_charge_below_percent") && !getChk("th_on_battery_low");
  // A UPS can have a condition of its own even when the general ones are all off.
  const uncovered = Array.from(document.querySelectorAll("#upsList .ups-cfg")).some((div) =>
    ["o_obs", "o_rbm", "o_cbp"].every((c) => !div.querySelector("." + c).value.trim()) && div.querySelector(".o_obl").value !== "on");
  show("warn_dry_run", getChk("s_dry_run"));
  show("warn_no_condition", noTrigger && (uncovered || !document.querySelector("#upsList .ups-cfg")));
  show("warn_keep_off", !getChk("th_keep_shutdown_on_comm_loss"));
  show("warn_keep_timer", getChk("th_keep_shutdown_on_comm_loss") && empty("th_on_battery_seconds"));
  show("warn_comm_loss", !empty("th_comm_loss_shutdown_after_min"));
  show("warn_rearm", empty("th_rearm_after_mains_min"));
  show("warn_abort", getChk("th_cluster_abort_on_prep_failure"));
  show("warn_selftest_off", !getChk("selftest_enabled"));
  const self = applianceChoice();
  show("warn_self_unknown", !!guestStopRow() && self.vmid === null && !self.external);
  syncInherited();
  updateUnreachableHint();
  updateClusterBudgetHint();
}

// ===== time zone ============================================================
// A list instead of free text. The names come from the browser; a few of them it still
// lists under names the zone database has replaced, and the system only accepts names it
// has a file for (deploy/pve-usv-agent.sh).
const ZONE_RENAMED = {
  "Africa/Asmera": "Africa/Asmara", "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
  "America/Catamarca": "America/Argentina/Catamarca", "America/Cordoba": "America/Argentina/Cordoba",
  "America/Jujuy": "America/Argentina/Jujuy", "America/Mendoza": "America/Argentina/Mendoza",
  "America/Coral_Harbour": "America/Atikokan", "America/Godthab": "America/Nuuk",
  "America/Indianapolis": "America/Indiana/Indianapolis", "America/Louisville": "America/Kentucky/Louisville",
  "Asia/Calcutta": "Asia/Kolkata", "Asia/Katmandu": "Asia/Kathmandu", "Asia/Rangoon": "Asia/Yangon",
  "Asia/Saigon": "Asia/Ho_Chi_Minh", "Atlantic/Faeroe": "Atlantic/Faroe", "Europe/Kiev": "Europe/Kyiv",
  "Pacific/Enderbury": "Pacific/Kanton", "Pacific/Ponape": "Pacific/Pohnpei", "Pacific/Truk": "Pacific/Chuuk",
};
let zones = null;   // null: not asked yet; []: this browser has no list

function setTimezone(value) {
  value = value || "";
  if (zones === null) {
    const names = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
    zones = names.length ? [...new Set([...names.map((z) => ZONE_RENAMED[z] || z), "UTC"])].sort() : [];
  }
  const el = $("tz_timezone");
  if (!zones.length) {
    // Without a list the name has to be typed, as before.
    if (el.tagName === "SELECT") {
      const input = document.createElement("input");
      input.id = el.id;
      input.className = el.className;
      input.placeholder = "Europe/Berlin";
      el.replaceWith(input);
    }
    $("tz_timezone").value = value;
    return;
  }
  const now = lastStatus && lastStatus.appliance.timezone;
  const groups = {};
  zones.forEach((z) => { const g = z.includes("/") ? z.split("/")[0] : ""; (groups[g] = groups[g] || []).push(z); });
  const option = (z) => `<option value="${esc(z)}">${esc(z.replace(/_/g, " "))}</option>`;
  el.innerHTML = `<option value="">${esc(now ? t("sys.tzKeepNow", { zone: now }) : t("sys.tzKeep"))}</option>`
    // A stored name this browser does not know stays selectable, or saving would drop it.
    + (value && !zones.includes(value) ? option(value) : "")
    + (groups[""] || []).map(option).join("")
    + Object.keys(groups).filter(Boolean).map((g) => `<optgroup label="${esc(g)}">${groups[g].map(option).join("")}</optgroup>`).join("");
  el.value = value;
}

// ===== system: history, password, backup ====================================
// Size and age of the stored history, next to its switch. Informational only: a failed
// read leaves the line empty rather than blocking the settings page.
async function refreshHistoryInfo() {
  const el = $("hist_size");
  try {
    const i = await api("/api/history/info");
    if (i.size_bytes == null) { el.textContent = "–"; return; }
    const mb = i.size_bytes / 1048576;
    el.textContent = t("msg.hist_size", {
      size: mb >= 10 ? mb.toFixed(0) + " MB" : mb >= 0.1 ? numText(mb) + " MB" : Math.ceil(i.size_bytes / 1024) + " KB",
      since: i.oldest ? fmtTs(i.oldest, "date") : "–",
    });
  } catch (_) { el.textContent = "–"; }
}

$("hist_clear").onclick = async () => {
  if (!confirm(t("confirm.clearHistory"))) return;
  try { await api("/api/history", "DELETE"); } catch (e) { $("hist_size").textContent = e.message; return; }
  refreshHistoryInfo();
};

$("pwForm").onsubmit = async (e) => {
  e.preventDefault();
  if ($("chg_pw").value.length < 6) { say($("pwMsg"), "bad", t("err.pw_short")); $("chg_pw").focus(); return; }
  try {
    await api("/api/password", "POST", {
      current_password: getVal("cur_pw"), new_password: getVal("chg_pw"),
    });
    say($("pwMsg"), "ok", t("msg.pw_changed"));
    $("cur_pw").value = ""; $("chg_pw").value = "";
  } catch (err) { say($("pwMsg"), "bad", err.message); }
};

$("exportBtn").onclick = async () => {
  say($("backupMsg"), "busy", t("msg.exporting"));
  try {
    const res = await fetch("/api/config/export");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const dispo = res.headers.get("Content-Disposition") || "";
    const m = dispo.match(/filename="([^"]+)"/);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = m ? m[1] : "pve-usv-config.json";
    a.click();
    URL.revokeObjectURL(a.href);
    say($("backupMsg"), "ok", t("msg.export_done"));
  } catch (e) { say($("backupMsg"), "bad", e.message); }
};

$("importBtn").onclick = () => $("importFile").click();
$("importFile").onchange = async () => {
  const file = $("importFile").files[0];
  if (!file) return;
  if (!confirm(t("confirm.import"))) { $("importFile").value = ""; return; }
  say($("backupMsg"), "busy", t("msg.importing"));
  try {
    const data = JSON.parse(await file.text());
    currentConfig = await api("/api/config/import", "POST", data);
    await loadConfig();
    say($("backupMsg"), "ok", t("msg.import_done"));
  } catch (e) { say($("backupMsg"), "bad", e.message); }
  $("importFile").value = "";
};

// ===== system: update =======================================================
let activeUpdateJob = null;  // job_id of the upload we are currently tracking
let updateStartedAt = null;  // ms timestamp of the current upload, for stuck-queue detection

// What the last look at the releases page found. Nothing is claimed before the first one.
function drawReleaseCheck(c) {
  const el = $("updCheckMsg");
  if (!c || !c.checked_at) { say(el, "", ""); return; }
  if (c.error) say(el, "hint", t("msg.upd_check_failed", { err: c.error }));
  else if (c.available) say(el, "news", t("app.update", { version: c.available }));
  else { say(el, "ok", t("msg.upd_current", { time: fmtTs(c.checked_at, "minute") })); return; }
  el.insertAdjacentHTML("beforeend", `<a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(t("app.update_open"))}</a>`);
}

$("updCheckBtn").onclick = async () => {
  $("updCheckBtn").disabled = true;
  say($("updCheckMsg"), "busy", t("msg.testing"));
  try {
    drawReleaseCheck(await api("/api/update/check", "POST"));
    refreshStatus();
  } catch (e) { say($("updCheckMsg"), "bad", e.message); }
  $("updCheckBtn").disabled = false;
};

async function refreshUpdateStatus() {
  let r;
  try { r = await api("/api/update/status"); } catch (_) { return null; }
  $("upd_version").textContent = r.version;
  drawReleaseCheck(r.check);
  if (deployment === "docker") return r;  // no agent queue/log to render; UI shows guidance instead

  // diagnose block (read-only): queue + agent log tail
  const pend = (r.pending && r.pending.length)
    ? t("upd.queueN", { n: r.pending.length, list: r.pending.join(", ") })
    : t("upd.queueEmpty");
  $("upd_diag").textContent = pend + "\n\n" + (r.log_tail || t("upd.noLog"));

  // Only show a result for the CURRENT upload (activeUpdateJob, else the last uploaded).
  const cur = activeUpdateJob || r.last_job;
  const res = r.result;
  const el = $("upd_result");
  if (res && cur && res.job_id === cur) {
    const vb = res.version_before, va = res.version_after;
    const ver = (vb || va) ? ` [${vb || "?"} → ${va || "?"}]` : "";
    say(el, res.ok ? "ok" : "bad", (res.message || "") + ver + (res.ts ? " (" + fmtTs(res.ts) + ")" : ""));
  } else if (r.pending && r.pending.length) {
    // A stuck queue is the classic symptom of a missing/inactive queue-drainer (timer not
    // installed after a cross-version bootstrap). Surface the one-time recovery command
    // instead of a perpetual "in queue" message once the drainer looks inactive or the job
    // has been waiting too long.
    const stalled = r.agent_drainer === false ||
      (updateStartedAt && (Date.now() - updateStartedAt) > 45000);
    say(el, stalled ? "hint" : "busy", t(stalled ? "warn.upd_stuck" : "msg.upd_queued"));
  } else say(el, "", "");  // never present an older job's result as the current outcome
  return r;
}

function pollUpdate(jobId, prevVersion, tries = 0) {
  // The service restarts mid-update, so transient fetch failures are expected. Resolve
  // once THIS job's result is in, or the running version changed (restart completed).
  setTimeout(async () => {
    const r = await refreshUpdateStatus();
    const mine = r && r.result && r.result.job_id === jobId;
    const restarted = r && r.version && prevVersion && r.version !== prevVersion;
    const out = $("updateMsg");
    if (mine) {
      if (r.result.ok === false) say(out, "bad", t("msg.upd_failed"));
      else say(out, "ok", t("msg.upd_applied", { version: r.version }));
      refreshEvents();
      return;
    }
    if (restarted) {
      say(out, "ok", t("msg.upd_restarted", { version: r.version }));
      refreshEvents();
      return;
    }
    if (tries < 60) pollUpdate(jobId, prevVersion, tries + 1);
    else say(out, "hint", t("msg.upd_no_reply") + ". " + t("warn.upd_stuck"));
  }, 3000);
}

// One upload path for both the file picker and drag & drop. The backend validates the
// archive by content, so nothing here needs to second-guess the file name.
async function uploadUpdatePackage(file) {
  if (!file) return;
  if (!confirm(t("confirm.update"))) return;
  const out = $("updateMsg");
  say(out, "busy", t("msg.uploading"));
  try {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch("/api/update/upload", { method: "POST", body: form });
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
    activeUpdateJob = data.job_id;
    updateStartedAt = Date.now();
    const done = t("msg.upd_uploaded", { version: data.package_version || "?" });
    if (data.same_version) say(out, "hint", done + " " + t("warn.upd_same_version", { version: data.running_version }));
    else say(out, "busy", done);
    pollUpdate(data.job_id, data.running_version);
  } catch (e) { say(out, "bad", e.message); }
}

$("updateBtn").onclick = () => $("updateFile").click();
$("updateFile").onchange = async () => {
  await uploadUpdatePackage($("updateFile").files[0]);
  $("updateFile").value = "";
};

// Drag & drop onto the update section — the way out when a browser's file picker greys the
// package out (Safari and compound extensions, see the accept list in index.html).
(function initUpdateDrop() {
  const card = $("updCard");
  const stop = (e) => { e.preventDefault(); e.stopPropagation(); };
  ["dragenter", "dragover"].forEach((ev) =>
    card.addEventListener(ev, (e) => { stop(e); card.classList.add("dropping"); })
  );
  ["dragleave", "drop"].forEach((ev) =>
    card.addEventListener(ev, (e) => { stop(e); card.classList.remove("dropping"); })
  );
  card.addEventListener("drop", (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) uploadUpdatePackage(file);
  });
})();
