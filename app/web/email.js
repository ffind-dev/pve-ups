"use strict";
// E-mail notification targets (#46): cards under Settings -> Notifications, next to the
// webhooks and built the same way. The password follows the convention of every other
// secret here: empty = unchanged (sent as the placeholder, reconciled by the server).

const EMAIL_TLS = [["starttls", t("mailtls.starttls")], ["implicit", t("mailtls.implicit")],
                   ["none", t("mailtls.none")]];

function nextEmailId() {
  return newCardId("email", "#emailList .m_id",
                   currentConfig && (currentConfig.notifications || {}).email);
}

function renderEmails(list) {
  const box = $("emailList");
  if (!box) return;
  box.innerHTML = "";
  (list || []).forEach((m) => addEmailCard(m, false));
  updateEmailDelivery();
}

function updateEmailDelivery() {
  const seen = (lastStatus && lastStatus.email) || [];
  document.querySelectorAll("#emailList .ups-cfg").forEach((card) => {
    const note = card.querySelector(".m_deliv");
    const idEl = card.querySelector(".m_id");
    if (!note || !idEl) return;
    const state = seen.find((x) => x.id === idEl.value);
    const failed = state && state.last_delivery_ok === false;
    note.hidden = !failed;
    note.innerHTML = failed
      ? `${svgIcon("i-alert")}<span>${esc(t("notif.lastFailed", { err: state.last_delivery_error || "?" }))}</span>`
      : "";
  });
}

function addEmailCard(m, open) {
  m = m || {};
  const id = m.id || nextEmailId();
  const div = document.createElement("details");
  div.className = "ups-cfg";
  if (open !== false) div.open = true;
  const pwPh = m.password === SECRET_PLACEHOLDER ? t("cfg.unchanged") : "";
  div.innerHTML = `
    <summary class="cfg-head">${svgIcon("i-bell")}<span class="cfg-title m_sum_name"></span><span class="cfg-sub m_sum_to"></span></summary>
    <input type="hidden" class="m_id" value="${esc(id)}" />
    <p class="warnnote m_deliv" hidden></p>
    <label class="switch" title="${esc(t("mail.enabledTitle"))}"><input type="checkbox" class="m_enabled" ${m.enabled ? "checked" : ""} /><span>${esc(t("mail.enabled"))}</span></label>
    <div class="row">
      <label title="${esc(t("notif.nameTitle"))}">${esc(t("cfg.name"))} <input class="m_name" value="${esc(m.name || "")}" placeholder="${esc(id)}" /></label>
      <label title="${esc(t("mail.hostTitle"))}">${esc(t("mail.host"))} <input class="m_host" value="${esc(m.host || "")}" placeholder="smtp.example.com" /></label>
      <label style="flex:0 0 110px">${esc(t("mail.port"))} <input class="m_port" type="number" min="1" max="65535" value="${esc(m.port || 587)}" /></label>
    </div>
    <div class="row">
      <label title="${esc(t("mail.tlsTitle"))}">${esc(t("mail.tls"))} <select class="m_tls">${opts(EMAIL_TLS, m.tls || "starttls")}</select></label>
      <label class="switch" title="${esc(t("mail.verifyTitle"))}" style="align-self:flex-end"><input type="checkbox" class="m_verify" ${m.verify_tls === false ? "" : "checked"} /><span>${esc(t("mail.verify"))}</span></label>
    </div>
    <div class="row">
      <label>${esc(t("mail.username"))} <input class="m_user" value="${esc(m.username || "")}" autocomplete="off" placeholder="${esc(t("notif.authOptional"))}" /></label>
      <label>${esc(t("mail.password"))} <input class="m_pass" type="password" autocomplete="new-password" placeholder="${esc(pwPh)}" /></label>
    </div>
    <div class="row">
      <label title="${esc(t("mail.senderTitle"))}">${esc(t("mail.sender"))} <input class="m_sender" value="${esc(m.sender || "")}" placeholder="pve-ups@example.com" /></label>
      <label title="${esc(t("mail.recipientsTitle"))}">${esc(t("mail.recipients"))} <input class="m_to" value="${esc((m.recipients || []).join(", "))}" placeholder="ops@example.com, oncall@example.com" /></label>
    </div>
    <div class="row">
      <label title="${esc(t("notif.minSeverityTitle"))}">${esc(t("notif.minSeverity"))} <select class="m_min_severity">${opts(WEBHOOK_LEVELS, m.min_severity || "warning")}</select></label>
    </div>
    <label class="switch" title="${esc(t("notif.configHintsTitle"))}"><input type="checkbox" class="m_config_hints" ${m.config_hints === false ? "" : "checked"} /><span>${esc(t("notif.configHints"))}</span></label>
    <p class="help">${esc(t("mail.help"))}</p>
    <div class="row" style="margin:0;align-items:center">
      <button class="btn-ghost btn-sm m_test" style="flex:0 0 auto">${esc(t("mail.test"))}</button>
      <button class="btn-ghost btn-sm m_del" style="flex:0 0 auto">${esc(t("mail.remove"))}</button>
      <span class="muted m_msg"></span>
    </div>`;
  const updSum = () => {
    const nm = div.querySelector(".m_name").value.trim() || id;
    const to = div.querySelector(".m_to").value.trim();
    const on = div.querySelector(".m_enabled").checked;
    div.querySelector(".m_sum_name").textContent = nm + (on ? "" : " (" + t("notif.disabled") + ")");
    div.querySelector(".m_sum_to").textContent = to ? "· " + to.slice(0, 60) : "";
  };
  const tlsPort = () => {
    // The usual port for the chosen encryption, unless one was typed already.
    const port = div.querySelector(".m_port");
    const std = { starttls: "587", implicit: "465", none: "25" };
    if (Object.values(std).includes(port.value) || !port.value) port.value = std[div.querySelector(".m_tls").value];
  };
  div.querySelector(".m_tls").onchange = tlsPort;
  ["m_name", "m_to"].forEach((c) => { div.querySelector("." + c).oninput = updSum; });
  div.querySelector(".m_enabled").onchange = updSum;
  div.querySelector(".m_test").onclick = (e) => { e.preventDefault(); testEmail(div); };
  div.querySelector(".m_del").onclick = (e) => { e.preventDefault(); div.remove(); };
  $("emailList").appendChild(div);
  updSum();
}

function emailFromCard(div) {
  const q = (s) => div.querySelector(s);
  const pw = q(".m_pass").value;
  return {
    id: q(".m_id").value,
    name: q(".m_name").value.trim(),
    enabled: q(".m_enabled").checked,
    host: q(".m_host").value.trim(),
    port: Number(q(".m_port").value) || 587,
    tls: q(".m_tls").value,
    verify_tls: q(".m_verify").checked,
    username: q(".m_user").value.trim(),
    password: pw === "" ? SECRET_PLACEHOLDER : pw,
    sender: q(".m_sender").value.trim(),
    recipients: q(".m_to").value,   // raw text: the server splits it (EmailConfig)
    min_severity: q(".m_min_severity").value,
    config_hints: q(".m_config_hints").checked,
  };
}

function currentEmailList() {
  return Array.from(document.querySelectorAll("#emailList .ups-cfg"))
    .map(emailFromCard).filter((m) => m.host || m.name);
}

async function testEmail(div) {
  const msg = div.querySelector(".m_msg");
  msg.textContent = t("msg.testing");
  try {
    const r = await api("/api/test/email", "POST", emailFromCard(div));
    msg.textContent = (r.ok ? "✓ " : "✗ ") + r.message;
  } catch (e) { msg.textContent = "✗ " + e.message; }
}

if ($("addEmailBtn")) $("addEmailBtn").onclick = (e) => { e.preventDefault(); addEmailCard({}, true); };
