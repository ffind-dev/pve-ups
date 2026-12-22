"use strict";
// Outage views: the interactive simulation (#58) and the replay of a recorded outage in
// the history (#59). Both get the same step list from the server (app/trace.py,
// to_steps): one step per event the engine wrote, with the UPS, host and cluster states of
// that moment. The simulation's steps come from the real engine run in a sandbox, so its
// texts are the very event-log lines a real outage writes (English, like the log).
// Both draw the same three things from it: what happened when, which UPS feeds which
// target, and why each target went down or stayed. Copyright 2026 Florian Finder

// "T+12:30" for a simulated offset; real clock time for a replay.
function simOffset(tSec, opts) {
  if (tSec === null || tSec === undefined) return "–";
  if (opts && opts.replay && opts.start) return fmtTs(opts.start + tSec, "time");
  const s = Math.max(0, Math.round(tSec));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const z = (n) => String(n).padStart(2, "0");
  return "T+" + (h ? `${h}:${z(m)}:${z(sec)}` : `${m}:${z(sec)}`);
}

function simNames(result) {
  const ups = {}, hosts = {};
  (result.ups || []).forEach((u) => { ups[u.id] = u.name || u.id; });
  (result.hosts || []).forEach((h) => { hosts[h.key] = h.name || h.key; });
  return { ups, hosts };
}

function simStepText(step) {
  const d = step.data || {};
  const p = { ...d };
  if (step.kind === "end") {
    const all = Object.values(step.hosts || {});
    p.down = all.filter((h) => h.state === "down").length;
    p.total = all.length;
  }
  const key = "sim.step." + step.kind;
  const text = t(key, p);
  return text === key ? (d.text || step.kind) : text;
}

function simWarningText(w, names) {
  const p = { ...w };
  if (Array.isArray(w.staying)) p.staying = w.staying.join(", ");
  if (Array.isArray(w.hosts)) p.hosts = w.hosts.join(", ");
  if (w.kind === "quorum") {
    // Worded here from the numbers, so no English sentence lands in a translated UI.
    const lost = [];
    if (w.corosync_ok === false) lost.push(t("sim.warn.quorumCorosync", { kept: w.kept, total: w.total }));
    if (w.mon_ok === false) lost.push(t("sim.warn.quorumCeph", { up: w.mons_up, total: w.mons }));
    p.what = lost.length ? lost.join(t("sim.warn.and")) : (w.reason || "");
  }
  return t("sim.warn." + w.kind, p);
}

// One line of the log. Shared by the simulation and the replay.
function simStepItem(s, i, opts) {
  const d = s.data || {};
  const tone = d.severity === "critical" ? "crit" : d.severity === "warning" ? "hot" : "none";
  return `<li><button type="button" data-i="${i}" class="sim-step t-${tone}">
      <span class="muted">${esc(simOffset(s.t, opts))}</span>
      <span class="code">${s.code ? Number(s.code) : ""}</span>
      <span>${esc(simStepText(s))}${
        d.duration_s ? ` <span class="muted">· ${esc(t("sim.took", { s: d.duration_s }))}</span>` : ""}${
        d.detail ? `<span class="d">${esc(d.detail)}</span>` : ""}</span></button></li>`;
}

const SIM_LOOK = {
  mains: ["ok", "i-plug"], battery: ["hot", "i-bolt"], low: ["hot", "i-battlow"], lost: ["none", "i-nolink"],
  triggered: ["crit", "i-power"], lost_triggered: ["crit", "i-power"], bypass: ["none", "i-info"], other: ["none", "i-info"],
};
const simLook = (state) => SIM_LOOK[state] || SIM_LOOK.other;
const simStateText = (state) => {
  const key = "sim.state." + state, text = t(key);
  return text === key ? state : text;
};
const simDead = (state) => state === "triggered" || state === "lost_triggered";

// The columns at one step. ``readings``: what the simulated UPS report (simulation only).
function simSupply(r, s, readings, live) {
  const now = s.ups || {};
  return {
    ups: (r.ups || []).map((u) => {
      const state = now[u.id] || "mains", [tone, icon] = simLook(state), left = readings && readings[u.id];
      return { id: u.id, name: u.name, tone, icon, text: simStateText(state),
        vals: left && known(left.runtime_min)
          ? `<span class="val">${svgIcon("i-clock")}${esc(t("sim.runtimeLeft", { min: numText(left.runtime_min) }))}</span>` : "" };
    }),
    targets: (r.hosts || []).map((h) => {
      const st = (s.hosts || {})[h.key] || {}, feeds = h.feeds || [], w = (r.why || []).find((x) => x.key === h.key) || {};
      const out = feeds.filter((f) => (now[f] || "mains") !== "mains");
      const type = live && (((lastStatus && lastStatus.hosts) || []).find((x) => x.id === h.key) || {}).type;
      return { id: h.key, name: h.name + (h.this_host ? " ★" : ""), icon: TYPE_ICONS[type] || "i-server",
        sub: [h.cluster ? t("sim.chip.cluster", { name: h.cluster }) : "", h.site].filter(Boolean).join(" · "),
        policy: policyWord(feeds, w.policy), feeds, half: out.length < feeds.length && w.policy !== "any" ? out : [],
        state: simResult(st.state === "down", st.state === "due", st.stage) };
    }),
  };
}

function simResult(down, due, stage) {
  return down ? toneHtml("none", "i-power", stage ? t("sim.result.down", { stage }) : t("sim.result.downNoStage"))
    : due ? toneHtml("hot", "i-clock", t("sim.result.due")) : toneHtml("ok", "i-check", t("sim.result.stays"));
}

// What happened when: the changes between two steps, one line per kind and moment. ``at``
// is the step being looked at; what a recording holds after it is drawn as still to come.
function simCourse(r, at, opts) {
  const names = simNames(r), out = [];
  let ups = {}, hosts = {}, clusters = {};
  (r.steps || []).forEach((s, i) => {
    const time = simOffset(s.t, opts), next = i > at;
    // Same kind, same moment: one line with all names.
    const add = (key, name, line) => {
      const same = out.find((x) => x.key === key && x.time === time && x.next === next);
      if (same) same.names.push(name); else out.push({ key, time, next, names: [name], ...line });
    };
    if (i === at + 1) out.push({ marker: true });
    if (s.kind === "restart") out.push({ time, next, tone: "info", icon: "i-info", what: t("sim.step.restart"), names: [] });
    Object.entries(s.ups || {}).forEach(([id, state]) => {
      const was = ups[id] || "mains";
      if (state === was || (simDead(state) && simDead(was))) return;
      const [tone, icon] = simLook(state);
      add("u" + state, names.ups[id] || id, { tone, icon, what: simDead(state) ? t("course.trigger")
        : state === "battery" && was === "mains" ? t("course.power_gone")
          : state === "mains" ? t("course.mains_back") : simStateText(state) });
    });
    Object.entries(s.clusters || {}).forEach(([name, c]) => {
      const was = clusters[name] || {};
      if (c.mode && c.mode !== was.mode) {
        out.push({ time, next, tone: "info", icon: "i-cluster", what: t("sim.chip.mode." + c.mode), names: [t("sim.chip.cluster", { name })] });
      }
      if (c.prep && c.prep !== was.prep) {
        const bad = c.prep === "failed";
        out.push({ time, next, tone: bad ? "crit" : "info", icon: bad ? "i-stop" : "i-cluster",
          what: t("sim.chip.prep." + c.prep), names: [t("sim.chip.cluster", { name })] });
      }
    });
    Object.entries(s.hosts || {}).forEach(([key, h]) => {
      const was = (hosts[key] || {}).state;
      if (h.state === "down" && was !== "down") {
        add("d" + (h.stage || ""), names.hosts[key] || key, { tone: "none", icon: "i-power", what: t("course.shutdown"),
          right: h.stage ? t("course.stage", { stage: h.stage }) : "" });
      }
    });
    if (s.kind === "end") out.push({ time, next, tone: "none", icon: "i-check", what: simStepText(s), names: [] });
    ups = s.ups || ups;
    hosts = s.hosts || hosts;
    clusters = s.clusters || clusters;
  });
  if (!out.some((x) => x.marker)) out.push({ marker: true });
  const here = (r.steps || [])[at];
  // Nothing has happened yet: a marker alone would say nothing.
  if (out.length < 2) return "";
  return sequenceHtml(out.map((x) => x.marker
    ? { now: opts.clock || simOffset(here ? here.t : 0, opts), label: t("col.now") }
    : { ...x, who: x.names.length ? boldNames(x.names) : "", right: esc(x.right || "") }));
}

function simClusterLine(s) {
  return Object.entries(s.clusters || {}).map(([name, c]) => {
    const bits = [];
    if (c.prep) bits.push(t("sim.chip.prep." + c.prep));
    if (c.mode) bits.push(t("sim.chip.mode." + c.mode));
    const bad = c.prep === "failed";
    return bits.length ? toneHtml(bad ? "crit" : "info", bad ? "i-stop" : "i-cluster", `${t("sim.chip.cluster", { name })}: ${bits.join(" · ")}`) : "";
  }).join("");
}

// "Why each target": the result so far, with the reason in words.
function simWhyRows(result, names) {
  const cap = (key, html) => `<td data-l="${esc(t(key))}">${html}</td>`;
  return (result.why || []).map((r) => {
    // Worded like the target settings: "UPS-A AND UPS-B" / "UPS-A OR UPS-B".
    const joiner = ` ${t(r.policy === "any" ? "hosts.policyOr" : "hosts.policyAnd")} `;
    const fed = (r.feeds || []).map((f) => names.ups[f] || f).join(joiner) || "–";
    let why = r.reason || "";
    if (r.result !== "down" && !r.due) {
      const waiting = (r.waiting || []).map((w) =>
        t("sim.waitingOne", { ups: names.ups[w.ups] || w.ups, state: simStateText(w.state) }));
      why = waiting.length
        ? t(r.policy === "any" ? "sim.waitingAny" : "sim.waitingAll", { list: waiting.join(", ") })
        : t("sim.result.noFeed");
    }
    return `<tr>${cap("col.target", `<b>${esc(r.name)}${r.this_host ? " ★" : ""}</b>`)}${cap("sim.why.feeds", esc(fed))}${
      cap("sim.why.result", simResult(r.result === "down", r.due, r.stage))}${cap("sim.why.reason", esc(why))}</tr>`;
  }).join("");
}

function simWarningsHtml(result, names) {
  return (result.warnings || []).map((w) => noteHtml(w.kind === "uninspected" ? "info" : "hot", esc(simWarningText(w, names)))).join("");
}

// The panels of an outage. ``opts``: {replay, start, onStep(i), ids}. ``draw`` shows step
// ``idx`` of ``result``; ``pinned`` says whether the reader chose that step.
class OutageView {
  constructor(root, opts = {}) {
    this.root = root;
    this.opts = opts;
    const head = (icon, title, more = "") => `<header><h2>${svgIcon(icon)}<span>${esc(title)}</span></h2>${more}</header>`;
    root.innerHTML = `
      <div class="panel o-course">${head("i-clock", t("sec.course"))}<ol class="seq"></ol></div>
      <div class="panel">${head("i-plug", t("sec.supply_chain"))}
        <div class="scroll-x"><div class="supply"></div></div><div class="seq-stay" hidden></div></div>
      <div class="sim-split">
        <div class="panel">${head("i-list", t("sim.why.title"))}
          <div class="scroll-x"><table class="table cards sim-why"><thead><tr><th>${esc(t("col.target"))}</th><th>${esc(t("sim.why.feeds"))}</th>
            <th>${esc(t("sim.why.result"))}</th><th>${esc(t("sim.why.reason"))}</th></tr></thead><tbody></tbody></table></div></div>
        <div class="panel">${head("i-list", t(opts.replay ? "hist.replayLog" : "sim.log"),
          `<button type="button" class="btn quiet push o-back" hidden>${esc(t("sim.backLive"))}</button>`)}<ol class="sim-log"></ol></div>
      </div>`;
    const q = (s) => root.querySelector(s);
    this.course = q(".seq");
    this.supply = new Supply(q(".supply"));
    this.chips = q(".seq-stay");
    this.why = q(".sim-why tbody");
    this.log = q(".sim-log");
    this.back = q(".o-back");
    this.log.onclick = (e) => {
      const b = e.target.closest(".sim-step");
      if (b) opts.onStep(Number(b.dataset.i));
    };
    this.back.onclick = () => opts.onStep(null);
  }

  draw(result, idx, pinned = false, clock = "") {
    const steps = result.steps || [], s = steps[idx], names = simNames(result), list = this.log;
    const o = { ...this.opts, clock };
    const nearBottom = list.scrollTop + list.clientHeight >= list.scrollHeight - 30;
    setHtml(list, steps.map((x, i) => simStepItem(x, i, o)).join(""));
    list.querySelectorAll(".sim-step").forEach((b) => {
      const n = Number(b.dataset.i);
      b.classList.toggle("is-current", n === idx);
      if (n === idx) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
    });
    const cur = list.querySelector(".is-current");
    if (!this.opts.replay && !pinned) { if (nearBottom) list.scrollTop = list.scrollHeight; } else if (cur) {
      // Keep the current step in view inside the list — by scrolling the list only, never
      // the page, so clicking a step or dragging the scrubber does not make the page jump.
      const lr = list.getBoundingClientRect(), cr = cur.getBoundingClientRect();
      if (cr.top < lr.top) list.scrollTop -= lr.top - cr.top;
      else if (cr.bottom > lr.bottom) list.scrollTop += cr.bottom - lr.bottom;
    }
    this.back.hidden = this.opts.replay || !pinned;
    const course = simCourse(result, idx, o);
    setHtml(this.course, course);
    this.root.querySelector(".o-course").hidden = !course;
    this.supply.update(simSupply(result, s || {}, pinned ? null : result.readings, !this.opts.replay));
    const line = simClusterLine(s || {});
    setHtml(this.chips, line);
    this.chips.hidden = !line;
    setHtml(this.why, simWhyRows(result, names));
  }
}

// Mount the replay of a recorded outage: controls into ``ctl``, panels into ``root``.
// ``opts.start``: when it began, epoch seconds. Returns {destroy()} to drop it again.
function mountOutagePlayer(root, ctl, result, opts = {}) {
  const steps = result.steps || [];
  let idx = 0, timer = null, speed = 1;
  ctl.innerHTML = `${btnHtml("sim-play", "i-play", t("sim.play"))}
    <div class="seg" role="group" aria-label="${esc(t("sim.speed"))}">${
      [1, 2, 4].map((x) => `<button type="button" data-speed="${x}">${x}×</button>`).join("")}</div>
    <input type="range" class="sim-scrub" min="0" max="${Math.max(0, steps.length - 1)}" value="0" aria-label="${esc(t("sim.scrub"))}">
    <span class="sim-clock"></span>`;
  const notes = document.createElement("div");
  notes.className = "stack";
  notes.innerHTML = simWarningsHtml(result, simNames(result)) + (opts.notes || "");
  const panels = document.createElement("div");
  panels.className = "stack";
  root.replaceChildren(notes, panels);
  const view = new OutageView(panels, { ...opts, replay: true, onStep: (i) => { stop(); show(i); } });
  const playBtn = ctl.querySelector(".sim-play"), scrub = ctl.querySelector(".sim-scrub");
  const label = (icon, key) => { playBtn.innerHTML = `${svgIcon(icon)}<span>${esc(t(key))}</span>`; };
  const setSpeed = (x) => {
    speed = x;
    ctl.querySelectorAll("[data-speed]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.speed) === x);
      b.setAttribute("aria-pressed", String(Number(b.dataset.speed) === x));
    });
  };

  function show(i) {
    idx = Math.max(0, Math.min(steps.length - 1, i));
    if (!steps[idx]) return;
    view.draw(result, idx);
    scrub.value = idx;
    ctl.querySelector(".sim-clock").textContent = simOffset(steps[idx].t, { ...opts, replay: true });
  }
  function stop() {
    if (timer) clearInterval(timer);
    timer = null;
    label("i-play", "sim.play");
  }
  function play() {
    if (idx >= steps.length - 1) show(0);
    label("i-pause", "sim.pause");
    timer = setInterval(() => {
      if (idx >= steps.length - 1) { stop(); return; }
      show(idx + 1);
    }, 1400 / speed);
  }
  playBtn.onclick = () => (timer ? stop() : play());
  ctl.querySelectorAll("[data-speed]").forEach((b) => {
    b.onclick = () => {
      setSpeed(Number(b.dataset.speed));
      if (timer) { stop(); play(); }
    };
  });
  scrub.oninput = () => { stop(); show(Number(scrub.value)); };
  setSpeed(1);
  show(0);
  return { destroy() { stop(); root.innerHTML = ""; ctl.innerHTML = ""; } };
}

// --- Simulation tab: an interactive, time-driven simulation (#58) ----------------------
// The server runs the real engine in a sandbox (app/simulate.py); this view only holds a
// session id, sends UPS changes and lets simulated time run. Everything shown comes back
// from the engine itself, so it is the event log a real outage would write.
const SIM_STATES = ["mains", "battery", "low", "lost"];
const sim = {
  sid: null, states: {}, running: false, speed: 60, busy: false, timer: null,
  result: null, pinned: null,   // pinned: index of a past step being looked at, or null
  view: null,                   // the panels, while there is a result
  // gen: bumped by "Start over" and "End simulation" — a reply of an older generation is
  // dropped instead of bringing back a session that is gone. pendingUps / queued: UPS
  // switches and manual steps made while a request is in flight, sent right after it.
  gen: 0, pendingUps: {}, queued: null,
};

function simUpsList() { return (lastStatus && lastStatus.ups) || []; }

function simRenderControls() {
  const box = $("simScenario");
  if (!box) return;
  const ups = simUpsList();
  // Nothing to simulate without a UPS: say so instead of offering a button that does nothing.
  $("simRunBtn").disabled = !ups.length;
  $("simPresets").parentElement.hidden = !ups.length;
  if (!ups.length) {
    setHtml(box, `<p class="muted">${esc(t("sim.empty"))}</p>`);
    return;
  }
  setHtml(box, ups.map((u) => {
    const cur = sim.states[u.id] || "mains";
    return `<div class="sim-ups"><b class="name">${esc(u.name || u.id)}</b>
      <div class="seg" role="group" aria-label="${esc(u.name || u.id)}">${SIM_STATES.map((st) => {
        const [tone, icon] = simLook(st), on = cur === st;
        return `<button type="button" class="t-${tone}${on ? " active" : ""}" aria-pressed="${on}" data-ups="${esc(u.id)}" data-st="${st}">${
          svgIcon(icon, "sm")}<span>${esc(simStateText(st))}</span></button>`;
      }).join("")}</div></div>`;
  }).join(""));
  box.onclick = (e) => {
    const b = e.target.closest("[data-st]");
    if (b) simSetStates({ [b.dataset.ups]: b.dataset.st });
  };
}

function simPresets() {
  const ups = simUpsList();
  const presets = [{ label: t("sim.preset.all"), icon: "i-bolt", set: Object.fromEntries(ups.map((u) => [u.id, "battery"])) }];
  const sites = {};
  ((lastStatus && lastStatus.hosts) || []).forEach((h) => {
    if (!h.site) return;
    sites[h.site] = sites[h.site] || new Set();
    (h.feeds || []).forEach((f) => sites[h.site].add(f.id));
  });
  Object.keys(sites).sort().forEach((site) => presets.push({
    label: t("sim.preset.site", { site }), icon: "i-bolt",
    set: Object.fromEntries(ups.map((u) => [u.id, sites[site].has(u.id) ? "battery" : "mains"])),
  }));
  if (ups.length) presets.push({ label: t("sim.preset.lostOne"), icon: "i-nolink", set: { [ups[0].id]: "lost" } });
  presets.push({ label: t("sim.preset.none"), icon: "i-plug", set: Object.fromEntries(ups.map((u) => [u.id, "mains"])) });
  $("simPresets").innerHTML = presets.map((p, i) =>
    `<button type="button" class="btn quiet" data-preset="${i}">${svgIcon(p.icon)}<span>${esc(p.label)}</span></button>`).join("");
  $("simPresets").onclick = (e) => {
    const b = e.target.closest("[data-preset]");
    if (b) simSetStates(presets[Number(b.dataset.preset)].set);
  };
}

function simSetStates(changes) {
  Object.assign(sim.states, changes);
  simRenderControls();
  if (!sim.sid) return;
  // Never dropped: sent now, or right after the request in flight (simFlush).
  Object.assign(sim.pendingUps, changes);
  simFlush();
}

// A manual step (next event, +1/+5 min) waits for a request in flight instead of being
// lost. The clock's own ticks are simply skipped while one runs.
function simAdvance(body) {
  if (!sim.sid) return;
  sim.queued = body;
  simFlush();
}

function simFlush() {
  if (sim.busy || !sim.sid) return;
  if (Object.keys(sim.pendingUps).length) {
    const ups = sim.pendingUps;
    sim.pendingUps = {};
    simCall(`/api/sim/${sim.sid}/ups`, { ups });
  } else if (sim.queued) {
    const body = sim.queued;
    sim.queued = null;
    simCall(`/api/sim/${sim.sid}/advance`, body);
  }
}

async function simCall(path, body) {
  if (sim.busy) return;
  const gen = sim.gen;
  sim.busy = true;
  try {
    const r = await api(path, "POST", body);
    if (gen !== sim.gen) return;  // started over or ended meanwhile: no longer ours
    sim.sid = r.sid;
    sim.result = r;
    simRender();
  } catch (e) {
    if (gen !== sim.gen) return;
    // An expired session (30 min idle), a restart, or a real outage the server will not
    // simulate next to (409): back to the start, saying why.
    const msg = String(e.message || e);
    simEnd(msg === "real outage in progress" ? t("sim.blocked")
      : msg.startsWith("Simulation expired") ? t("sim.expired") : msg);
  } finally {
    if (gen === sim.gen) {
      sim.busy = false;
      simFlush();
    }
  }
}

// Back to the view of a freshly loaded page: no session, no result, "Start simulation".
// The chosen UPS states stay, so the next run can start from them. ``message`` (optional)
// is shown next to the start button.
function simEnd(message) {
  if (sim.timer) clearInterval(sim.timer);
  sim.timer = null;
  sim.running = false;
  sim.gen += 1;  // whatever is still in flight is answered into nothing
  sim.busy = false;
  sim.pendingUps = {};
  sim.queued = null;
  if (sim.sid) api(`/api/sim/${sim.sid}`, "DELETE").catch(() => {});
  sim.sid = null;
  sim.result = null;
  sim.pinned = null;
  sim.view = null;
  $("simOut").innerHTML = "";
  setHtml($("simWarnings"), "");
  $("simClock").textContent = "T+0:00";
  $("simStatus").textContent = message || "";
  simRenderControls();
  simRenderButtons();
}

async function simStart() {
  // The clock first, then a new generation: nothing still in flight may touch the new run.
  simRun(false);
  sim.gen += 1;
  sim.busy = false;
  sim.pendingUps = {};
  sim.queued = null;
  sim.pinned = null;
  $("simStatus").textContent = "";
  if (sim.sid) { api(`/api/sim/${sim.sid}`, "DELETE").catch(() => {}); sim.sid = null; }
  const gen = sim.gen;
  await simCall("/api/sim/start", { ups: sim.states });
  if (gen === sim.gen && sim.sid) simRun(true);
}

function simRun(on) {
  sim.running = on;
  if (sim.timer) clearInterval(sim.timer);
  sim.timer = null;
  if (on) {
    sim.timer = setInterval(() => {
      if (sim.busy || !sim.sid) return;
      if (Object.keys(sim.pendingUps).length || sim.queued) simFlush();
      else simCall(`/api/sim/${sim.sid}/advance`, { seconds: sim.speed });
    }, 1000);
  }
  simRenderButtons();
}

function simStop() { simRun(false); }

function simRenderButtons() {
  const started = !!sim.sid;
  $("simRunBtn").hidden = started;
  $("simLive").hidden = !started;
  setHtml($("simPauseBtn"), `${svgIcon(sim.running ? "i-pause" : "i-play")}<span>${esc(t(sim.running ? "sim.pause" : "sim.resume"))}</span>`);
  document.querySelectorAll("#simRate [data-speed]").forEach((b) => {
    const on = Number(b.dataset.speed) === sim.speed;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", String(on));
  });
}

function simRender() {
  const r = sim.result;
  if (!r) return;
  // Every UPS change the server took is the truth; mirror it — except the switches made
  // since, which are still on their way (simFlush).
  Object.assign(sim.states, r.scenario || {}, sim.pendingUps);
  simRenderControls();
  $("simClock").textContent = simOffset(r.clock_s);
  if (r.all_down && sim.running) simStop();
  const steps = r.steps || [];
  const pinned = sim.pinned != null && sim.pinned < steps.length;
  sim.view = sim.view || new OutageView($("simOut"), { onStep: (i) => { sim.pinned = i; simRender(); } });
  sim.view.draw(r, pinned ? sim.pinned : steps.length - 1, pinned, pinned ? "" : simOffset(r.clock_s));
  setHtml($("simWarnings"), simWarningsHtml(r, simNames(r)));
}

function simMount() {
  simRenderControls();
  simPresets();
  $("simRunBtn").onclick = simStart;
  $("simPauseBtn").onclick = () => simRun(!sim.running);
  $("simResetBtn").onclick = simStart;
  $("simEndBtn").onclick = () => simEnd();
  // At most 30 simulated minutes: when nothing is pending, the clock must not race ahead.
  $("simNextBtn").onclick = () => simAdvance({ seconds: 1800, until_event: true });
  $("simPlus1").onclick = () => simAdvance({ seconds: 60 });
  $("simPlus5").onclick = () => simAdvance({ seconds: 300 });
  $("simRate").onclick = (e) => {
    const b = e.target.closest("[data-speed]");
    if (!b) return;
    sim.speed = Number(b.dataset.speed);
    simRenderButtons();
  };
  simRenderButtons();
}

// Rebuild the controls only when the set of UPS devices changed, so a scenario being put
// together is not reset by the next status poll.
// null, not "": with no UPS at all the id list IS "", and the tab would never be mounted.
let simUpsIds = null;
function simSync() {
  const ids = simUpsList().map((u) => u.id).join("|");
  if (ids === simUpsIds) return;
  simUpsIds = ids;
  simMount();
}

// Leaving the tab pauses the clock; the session waits (up to 30 min) for the return.
function leaveSimulation() { if (sim.running) simStop(); }
