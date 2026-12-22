"use strict";
// E-mail notification targets (#46): one page per target in the settings, built from the
// same parts as the webhooks (app.js). The password follows the convention of every other
// secret here: empty = unchanged (sent as the placeholder, reconciled by the server).

const EMAIL_TLS = [["starttls", t("mailtls.starttls")], ["implicit", t("mailtls.implicit")],
                   ["none", t("mailtls.none")]];
const EMAIL_PORTS = { starttls: "587", implicit: "465", none: "25" };

function nextEmailId() {
  return newCardId("email", "#emailList .m_id",
                   currentConfig && (currentConfig.notifications || {}).email);
}

function renderEmails(list) {
  $("emailList").replaceChildren();
  list.forEach((m) => addEmailCard(m));
}

function addEmailCard(m) {
  m = m || {};
  const id = m.id || nextEmailId();
  const div = entryElement("email:" + id, "ups-cfg");
  div.innerHTML = entryHead("m", id, t("btn.m_test"))
    + noteHtml("hot", "", "m_deliv", true)
    + sectionHtml("i-link", t("sec.channel"),
      fld("m_enabled", chk("m_enabled", m.enabled))
      + fld("m_name", inp("m_name", m.name, "mid", { placeholder: id }), { label: "cfg.name", hint: "channel_name" })
      + fld("m_host", inp("m_host", m.host, "mid", { placeholder: "smtp.example.com" }), { label: "mail.host" })
      + fld("m_tls", sel("m_tls", EMAIL_TLS, m.tls || "starttls"), { label: "mail.tls" })
      + fld("m_port", inp("m_port", m.port || 587, "num"), { label: "mail.port" })
      + fld("m_verify", chk("m_verify", m.verify_tls !== false), { label: "mail.verify" })
      + fld("m_user", inp("m_user", m.username, "mid", { autocomplete: "off" }), { label: "mail.username" })
      + fld("m_pass", secret("m_pass", m.password), { label: "mail.password", hint: "secret" }))
    + sectionHtml("i-mail", t("sec.mailaddr"),
      fld("m_sender", inp("m_sender", m.sender, "long", { placeholder: "pve-ups@example.com" }), { label: "mail.sender" })
      + fld("m_to", inp("m_to", (m.recipients || []).join(", "), "long", { placeholder: "ops@example.com, oncall@example.com" }), { label: "mail.recipients" }))
    + channelSelection("m", m)
    + `<p class="under">${esc(t("msg.mail_retry"))}</p>`;
  const q = (s) => div.querySelector(s);
  const stored = isStored(currentConfig && (currentConfig.notifications || {}).email, id);
  const updSum = () => {
    q(".m_sum_name").textContent = q(".m_name").value.trim() || (stored ? id : t("nav.new_channel"));
    q(".m_sum_sub").textContent = [t("opt.kind_email"), q(".m_to").value.trim(), q(".m_enabled").checked ? "" : t("nav.inactive")]
      .filter(Boolean).join(" · ");
  };
  q(".m_tls").onchange = () => {
    // The usual port for the chosen encryption, unless one was typed already.
    const port = q(".m_port");
    if (Object.values(EMAIL_PORTS).includes(port.value) || !port.value) port.value = EMAIL_PORTS[q(".m_tls").value];
  };
  ["m_name", "m_to"].forEach((c) => { q("." + c).oninput = updSum; });
  q(".m_enabled").onchange = updSum;
  q(".m_test").onclick = () => testEmail(div);
  q(".m_del").onclick = () => removeEntry(div, "notify", q(".m_sum_name").textContent, stored);
  $("emailList").appendChild(div);
  updSum();
  return div;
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
  say(msg, "busy", t("msg.testing"));
  try {
    const r = await api("/api/test/email", "POST", emailFromCard(div));
    sayTested(msg, r.ok, r.message, r.ok ? "res.sent_at" : "res.checked_at");
  } catch (e) { sayTested(msg, false, e.message); }
}
