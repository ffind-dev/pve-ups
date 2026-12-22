"use strict";
// Building blocks of the interface: icons, tones, banners, tooltips, the form line, the
// result line and the supply columns. No page logic in here. Loaded after i18n.js and
// before every page script. Copyright 2026 Florian Finder

const $ = (id) => document.getElementById(id);
const svgIcon = (id, cls = "") => `<svg class="icon${cls ? " " + cls : ""}" aria-hidden="true"><use href="#${id}"></use></svg>`;

// Everything that did not come from a dictionary goes through here before it becomes
// markup: device names, SNMP errors and Proxmox answers are not ours.
function esc(s) {
  return (s === null || s === undefined ? "" : String(s))
    .replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

const isPhone = () => window.matchMedia("(max-width: 760px)").matches;

// --- updating in place ----------------------------------------------------------------
// The status arrives every three seconds. Markup is only replaced when it changed, and
// focus and an open tooltip inside it survive the replacement.
function setHtml(el, html) {
  if (!el || el._html === html) return;
  const all = () => Array.from(el.querySelectorAll("a, button, input, select, [tabindex]"));
  const tips = () => Array.from(el.querySelectorAll("[data-tip]"));
  const focusAt = el.contains(document.activeElement) ? all().indexOf(document.activeElement) : -1;
  const tipAt = tipFor && el.contains(tipFor) ? tips().indexOf(tipFor) : -1;
  el._html = html;
  el.innerHTML = html;
  if (focusAt >= 0 && all()[focusAt]) all()[focusAt].focus({ preventScroll: true });
  if (tipAt >= 0) { if (tips()[tipAt]) showTip(tips()[tipAt]); else hideTip(); }
}

const TONES = ["ok", "hot", "crit", "info", "none", "plain"];
function setTone(el, name) {
  TONES.forEach((x) => el.classList.toggle("t-" + x, x === name));
}

// A state in words, always with its icon.
function toneHtml(name, icon, text, tip = "") {
  return `<span class="tone t-${name}"${tip ? tipAttr(tip) : ""}>${svgIcon(icon)}<span>${esc(text)}</span></span>`;
}

// --- tooltip --------------------------------------------------------------------------
// Explains a value that is on screen; never the only place for something to be done.
// Opens on pointer, focus and tap, closes with Escape. One element for the whole page.
let tipFor = null;
const tipAttr = (text) => ` data-tip="${esc(text)}" tabindex="0"`;

function showTip(el) {
  let box = $("tip");
  if (!box) {
    box = document.createElement("div");
    box.id = "tip";
    box.className = "tip";
    box.setAttribute("role", "tooltip");
    document.body.appendChild(box);
  }
  tipFor = el;
  box.textContent = el.dataset.tip;
  box.hidden = false;
  el.setAttribute("aria-describedby", "tip");
  const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
  const left = Math.max(8, Math.min(window.innerWidth - b.width - 8, r.left + r.width / 2 - b.width / 2));
  const above = r.top - b.height - 8;
  box.style.left = left + "px";
  box.style.top = (above >= 8 ? above : r.bottom + 8) + "px";
}

function hideTip() {
  if (tipFor) tipFor.removeAttribute("aria-describedby");
  tipFor = null;
  if ($("tip")) $("tip").hidden = true;
}

document.addEventListener("mouseover", (e) => {
  const el = e.target.closest && e.target.closest("[data-tip]");
  if (el) { if (el !== tipFor) showTip(el); } else if (tipFor && tipFor !== document.activeElement) hideTip();
});
document.addEventListener("focusin", (e) => {
  if (e.target.matches("[data-tip]")) showTip(e.target); else hideTip();
});
document.addEventListener("focusout", hideTip);
document.addEventListener("scroll", () => { if (tipFor) hideTip(); }, true);
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-tip]")) hideTip();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  hideTip();
  closePop();
});

// --- banner ---------------------------------------------------------------------------
// Draws into a fixed element, which stays in place for screen readers. ``b``: null, or
// {tone, icon, title, html (markup), more, solid, action: {label, run}, close}.
function setBanner(el, b) {
  if (!el) return;
  el.hidden = !b;
  if (!b) { el._html = null; el.innerHTML = ""; return; }
  el.className = "banner" + (b.solid ? " solid" : "");
  setTone(el, b.tone);
  setHtml(el, `<span class="bicon">${svgIcon(b.icon, "lg")}</span><div class="btext">`
    + (b.title ? `<b>${esc(b.title)}</b>` : "")
    + (b.html ? `<span class="bmsg">${b.html}</span>` : "")
    + (b.more ? `<small>${esc(b.more)}</small>` : "")
    + (b.action ? `<button type="button" class="btn quiet b-act">${esc(b.action.label)}</button>` : "")
    + (b.close ? `<button type="button" class="btn quiet only b-close" aria-label="${esc(t("btn.dismiss"))}">${svgIcon("i-x")}</button>` : "")
    + "</div>");
  if (b.action) el.querySelector(".b-act").onclick = b.action.run;
  if (b.close) el.querySelector(".b-close").onclick = b.close;
}

// --- result line ------------------------------------------------------------------------
// What a button did, right next to it. ``state``: "ok", "bad", "busy", "hint" or "news".
const SAY = { ok: ["ok", "i-check"], bad: ["crit", "i-stop"], hint: ["hot", "i-alert"], busy: ["none", "i-clock"], news: ["info", "i-sync"] };
function say(el, state, text) {
  if (!el) return;
  el.hidden = !text;
  el.classList.remove("old");
  if (!text) { el.innerHTML = ""; delete el.dataset.state; return; }
  const [name, icon] = SAY[state] || SAY.busy;
  el.dataset.state = state;
  setTone(el, name);
  el.innerHTML = svgIcon(icon) + `<span class="txt">${esc(text)}</span>`;
}

// --- form line ---------------------------------------------------------------------------
// Label, control, hint. ``o``: {label, ctl (markup), hint, hintName (what setHint() finds it
// by), unit, icon, row (class of the line, for hiding it), wide, under (markup below the
// control), hidden, group (several controls under one label)}. The first control in ``ctl``
// gets the id the label points to.
let fieldNo = 0;
function fieldHtml(o) {
  const id = "f" + (++fieldNo);
  const check = !o.group && /type="checkbox"/.test(o.ctl), described = o.hint || o.hintName;
  let ctl = o.group ? o.ctl
    : o.ctl.replace(/<(input|select|textarea)\b/, `<$1 id="${id}"${described ? ` aria-describedby="${id}h"` : ""}`);
  if (check) ctl = `<label class="check">${ctl}<span>${esc(o.label)}</span></label>`;
  else if (o.unit) ctl = `<div class="unit">${ctl}<span class="muted">${esc(o.unit)}</span></div>`;
  const label = check ? "<span></span>"
    : o.group ? `<span class="lbl" id="${id}l"><span>${esc(o.label)}</span></span>` : `<label class="lbl" for="${id}">${o.icon ? svgIcon(o.icon) : ""}<span>${esc(o.label)}</span></label>`;
  return `<div class="field${o.wide ? " wide" : ""}${o.row ? " " + o.row : ""}"${o.hintName ? ` data-hint="${o.hintName}"` : ""}${
    o.hidden ? " hidden" : ""}>${label}<div${o.group ? ` role="group" aria-labelledby="${id}l"` : ""}>${ctl}${o.under || ""}</div>${
    described ? `<div class="hint" id="${id}h"${o.hint ? "" : " hidden"}><span>${svgIcon("i-info", "sm")}<span class="hint-t">${
      esc(o.hint || "")}</span></span></div>` : ""}</div>`;
}

// A line without a control of its own: buttons, a fixed value, a list of check boxes.
function lineHtml(o) {
  return `<div class="field wide${o.row ? " " + o.row : ""}"${o.hidden ? " hidden" : ""}><span class="lbl">${
    o.label ? `<span>${esc(o.label)}</span>` : ""}</span><div>${o.html}</div></div>`;
}

function sectionHtml(icon, title, inner, o = {}) {
  return `<section class="sect${o.cls ? " " + o.cls : ""}"${o.hidden ? " hidden" : ""}><h2>${svgIcon(icon)}<span>${esc(title)}</span>${
    o.beta ? `<span class="tag">${esc(t("common.beta"))}</span>` : ""}</h2>${inner}</section>`;
}

// A warning that is always in view. ``cls`` keeps the element addressable.
function noteHtml(name, html, cls = "", hidden = false) {
  return `<p class="note t-${name}${cls ? " " + cls : ""}"${hidden ? " hidden" : ""}>${
    svgIcon(name === "info" ? "i-info" : "i-alert")}<span>${html}</span></p>`;
}

// Message at one field; an empty text takes it away again.
function fieldMsg(input, text, name = "crit") {
  const row = input.closest(".field");
  if (!row) return;
  let m = row.querySelector(".fmsg.auto");
  row.classList.toggle("bad", !!text && name === "crit");
  if (!text) { if (m) m.remove(); return; }
  if (!m) {
    m = document.createElement("p");
    m.className = "fmsg auto";
    (row.children[1] || row).appendChild(m);
  }
  setTone(m, name);
  m.innerHTML = svgIcon(name === "crit" ? "i-stop" : "i-alert") + `<span>${esc(text)}</span>`;
}

// --- details window ------------------------------------------------------------------------
// One at a time. Opens under the pointer after a short wait, or stays open on click and
// Enter; Escape, a second click or a click elsewhere closes it. ``anchor`` is the button,
// ``fill(box)`` draws the content and is called again on every update.
let pop = null;   // {anchor, box, fill, pinned}
let popTimer = null;

function placePop() {
  if (!pop) return;
  const { anchor, box } = pop;
  if (isPhone()) { box.style.left = box.style.top = ""; return; }
  const r = anchor.getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight;
  let x = r.left + r.width / 2 + 24;
  if (x + w > window.innerWidth - 12) x = r.left + r.width / 2 - 24 - w;
  box.style.left = Math.max(12, x) + "px";
  box.style.top = Math.max(12, Math.min(r.bottom - 1, window.innerHeight - h - 12)) + "px";
}

function openPop(anchor, fill, pinned) {
  if (pop && pop.anchor === anchor) { pop.pinned = pop.pinned || pinned; return; }
  closePop();
  const box = document.createElement("div");
  box.className = "pop";
  anchor.after(box);
  anchor.parentElement.classList.add("pop-open");
  anchor.setAttribute("aria-expanded", "true");
  pop = { anchor, box, fill, pinned };
  fill(box);
  placePop();
}

function closePop() {
  clearTimeout(popTimer);
  if (!pop) return;
  const { anchor, box } = pop;
  const inside = box.contains(document.activeElement);
  pop = null;
  box.remove();
  anchor.parentElement && anchor.parentElement.classList.remove("pop-open");
  anchor.setAttribute("aria-expanded", "false");
  if (inside && anchor.isConnected) anchor.focus({ preventScroll: true });
}

function refreshPop() {
  if (!pop) return;
  if (!pop.anchor.isConnected) { pop = null; return; }
  pop.fill(pop.box);
  placePop();
}

function bindPop(anchor, fill) {
  anchor.setAttribute("aria-expanded", "false");
  anchor.addEventListener("click", () => {
    if (pop && pop.anchor === anchor && pop.pinned) closePop();
    else openPop(anchor, fill, true);
  });
  const area = anchor.parentElement;
  area.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse") return;
    clearTimeout(popTimer);
    popTimer = setTimeout(() => { if (!pop || !pop.pinned) openPop(anchor, fill, false); }, 350);
  });
  area.addEventListener("pointerleave", (e) => {
    if (e.pointerType !== "mouse") return;
    clearTimeout(popTimer);
    popTimer = setTimeout(() => { if (pop && pop.anchor === anchor && !pop.pinned) closePop(); }, 200);
  });
}
document.addEventListener("click", (e) => {
  if (pop && !pop.box.contains(e.target) && !pop.anchor.contains(e.target)) closePop();
});
window.addEventListener("scroll", placePop, true);
window.addEventListener("resize", placePop);

// --- supply: which UPS feeds which target ----------------------------------------------------
// One column per UPS, one line per target, a plug where they meet. Used by the overview,
// the simulation, the replay and the preview in the settings; the caller only translates
// its data into:
//   ups:     [{id, name, tone, icon, text, vals (markup), foot (markup), pop(box)}]
//   targets: [{id, name, icon, sub, policy ("" | "AND"), feeds: [ups ids], half: [ups ids],
//              state (markup), pop(box)}]
function batteryHtml(pct, limit) {
  const fill = pct === null || pct === undefined
    ? '<path d="M7 11 16 3" stroke="currentColor" stroke-width="1.5"/>'
    : `<rect class="fill" x="3" y="3" width="${Math.max(1, 18 * Math.min(100, pct) / 100).toFixed(1)}" height="8"/>`;
  const mark = limit && pct !== null && pct !== undefined
    ? `<path class="mark" d="M${(3 + 18 * Math.min(100, limit) / 100).toFixed(1)} 0v14" stroke-width="1.2"/>` : "";
  return `<svg class="batt" aria-hidden="true" width="27" height="14" viewBox="0 0 27 14" fill="none">`
    + '<rect x="1" y="1" width="22" height="12" rx="1.5" stroke="currentColor" stroke-width="1.5"/>'
    + `<path d="M25.5 5v4" stroke="currentColor" stroke-width="2"/>${fill}${mark}</svg>`;
}

class Supply {
  constructor(root) {
    this.root = root;
    this.shape = "";
    this.pick = null;   // what the pointer or the focus is on: {ups} or {target}
  }

  update(m) {
    this.m = m;
    // Rebuilt only when the devices or their wiring change; values are filled in place.
    const shape = JSON.stringify([m.ups.map((u) => u.id), m.targets.map((h) => [h.id, h.feeds])]);
    if (shape !== this.shape) { this.shape = shape; this.build(); }
    const { ups, targets } = m;
    ups.forEach((u) => {
      const el = this.upsEl[u.id];
      setTone(el, u.tone);
      setHtml(el.querySelector(".ucard"), `<span class="side">${svgIcon(u.icon)}<b>${esc(u.name)}</b></span>
        <span class="main"><span class="head"><b>${esc(u.name)}</b><span class="tone">${esc(u.text || "")}</span></span>
        ${u.vals ? `<span class="vals">${u.vals}</span>` : ""}${u.foot ? `<span class="foot2">${u.foot}</span>` : ""}</span>`);
    });
    targets.forEach((h) => {
      const line = this.lineEl[h.id];
      setHtml(line.who, `${svgIcon(h.icon)}<span class="nm"><b>${esc(h.name)}</b><small>${esc(h.sub || "")}</small></span>`
        + (h.policy ? `<span class="pol">${esc(h.policy)}</span>` : ""));
      setHtml(line.state, h.state || "");
      ups.forEach((u) => {
        const c = line.cells[u.id];
        setTone(c, u.tone);
        const plug = c.querySelector(".plug");
        if (!plug) return;
        plug.classList.toggle("half", (h.half || []).includes(u.id));
        setHtml(plug, svgIcon(u.icon, "sm"));
        setHtml(c.querySelector(".upsname"), esc(u.name));
      });
    });
    this.mark();
  }

  build() {
    const { ups, targets } = this.m;
    const root = this.root;
    if (pop && root.contains(pop.anchor)) closePop();
    root.className = "supply" + (ups.length > 3 ? " many" : "") + (ups.length > 6 ? " wide" : "");
    root.style.setProperty("--n", Math.max(1, ups.length));
    root.replaceChildren();
    this.upsEl = {};
    this.lineEl = {};
    const div = (cls, parent) => {
      const e = document.createElement("div");
      e.className = cls;
      parent.appendChild(e);
      return e;
    };
    const button = (cls, parent, sel, fill) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = cls;
      parent.appendChild(b);
      const on = () => this.select(sel), off = () => this.select(null);
      parent.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") on(); });
      parent.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") off(); });
      b.addEventListener("focus", () => { if (b.matches(":focus-visible")) on(); });
      b.addEventListener("blur", off);
      if (fill) bindPop(b, fill);
      return b;
    };
    const lastRow = {};
    targets.forEach((h, i) => h.feeds.forEach((id) => { lastRow[id] = i; }));

    const top = div("line top", root);
    div("cap", top).textContent = t("col.target");
    ups.forEach((u) => {
      const c = div("ups", top);
      this.upsEl[u.id] = c;
      const find = () => this.m.ups.find((x) => x.id === u.id);
      button("ucard", c, { ups: u.id }, u.pop && ((box) => { const x = find(); if (x && x.pop) x.pop(box); }));
      if (lastRow[u.id] !== undefined) div("wire", c);
    });
    div("cap", top).textContent = t("col.state");
    targets.forEach((h, i) => {
      const line = div("line", root);
      const who = div("who", line);
      const find = () => this.m.targets.find((x) => x.id === h.id);
      const btn = button("", who, { target: h.id }, h.pop && ((box) => { const x = find(); if (x && x.pop) x.pop(box); }));
      const cells = {};
      ups.forEach((u) => {
        const fed = h.feeds.includes(u.id);
        const c = div("cell" + (fed ? " on" : ""), line);
        cells[u.id] = c;
        if (i <= (lastRow[u.id] ?? -1)) div("wire" + (i === lastRow[u.id] ? " end" : ""), c);
        if (fed) {
          div("plug", c);
          div("upsname", c);
        }
      });
      this.lineEl[h.id] = { el: line, who: btn, cells, state: div("state", line) };
    });
  }

  select(sel) {
    this.pick = sel;
    this.mark();
  }

  // Connected parts stay, the rest steps back.
  mark() {
    const p = this.pick;
    this.root.classList.toggle("picking", !!p);
    const { ups, targets } = this.m;
    const target = p && p.target ? targets.find((h) => h.id === p.target) : null;
    ups.forEach((u) => this.upsEl[u.id].classList.toggle("rel",
      !p || p.ups === u.id || !!(target && target.feeds.includes(u.id))));
    targets.forEach((h) => {
      const line = this.lineEl[h.id];
      line.el.classList.toggle("rel", !p || p.target === h.id || (!!p.ups && h.feeds.includes(p.ups)));
      line.el.classList.toggle("row-on", !!p && p.target === h.id);
      ups.forEach((u) => {
        const c = line.cells[u.id];
        c.classList.toggle("rel", !p || p.ups === u.id || (p.target === h.id && h.feeds.includes(u.id)));
        // On the way down to the chosen target the cable stays visible.
        c.classList.toggle("via", !!target && target.feeds.includes(u.id)
          && targets.indexOf(h) <= targets.indexOf(target));
      });
    });
  }
}

// --- what happens when -------------------------------------------------------------------------
// ``steps``: [{time, tone, icon, what, who (markup), right (markup), next}] and
// {now: "11:12", label} for the marker in between.
function sequenceHtml(steps) {
  return steps.map((s) => s.now !== undefined
    ? `<li class="now"><span>${esc(s.now)}</span><span class="dot"></span><span class="rule">${esc(s.label || "")}</span></li>`
    : `<li class="t-${s.tone}${s.next ? " next" : ""}"><span class="muted">${esc(s.time || "")}</span><span class="dot">${
      svgIcon(s.icon, "sm")}</span><b>${esc(s.what)}</b><span class="what">${s.who || ""}</span><span class="right">${s.right || ""}</span></li>`).join("");
}

// "7:36", "1:02:10"
function clockText(s) {
  s = Math.max(0, Math.round(s));
  const z = (n) => String(n).padStart(2, "0");
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}:${z(m)}:${z(s % 60)}` : `${m}:${z(s % 60)}`;
}

// A number the way the reader's language writes it.
function numText(v, digits = 1) {
  return Number(v).toLocaleString(LANG, { maximumFractionDigits: digits });
}

// "a, b and c"; long lists are cut to five names.
function listText(names) {
  if (names.length > 6) return t("ui.listMore", { list: names.slice(0, 5).join(", "), n: names.length - 5 });
  if (names.length < 2) return names.join("");
  return t("ui.listAnd", { list: names.slice(0, -1).join(", "), last: names[names.length - 1] });
}
