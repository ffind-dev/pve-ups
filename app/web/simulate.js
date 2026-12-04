"use strict";
// Outage views: the interactive simulation (#58) and the replay of a recorded outage in
// the history (#59). Both get the same step list from the server (app/trace.py,
// to_steps): one step per event the engine wrote, with the UPS, host and cluster states of
// that moment. The simulation's steps come from the real engine run in a sandbox, so its
// texts are the very event-log lines a real outage writes (English, like the log).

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

// One line of the step list. Shared by the simulation and the replay.
function simStepItem(s, i, names, opts, current, past) {
  const d = s.data || {};
  return `<li><button type="button" data-i="${i}" class="sim-step k-${esc(s.kind)} sev-${esc(d.severity || "")}${
      current ? " is-current" : ""}${past ? " is-past" : ""}">
      <span class="sim-t">${esc(simOffset(s.t, opts))}</span>
      ${s.code ? `<span class="sim-code">${Number(s.code)}</span>` : "<span class=\"sim-code\"></span>"}
      <span class="sim-text"><span>${esc(simStepText(s))}${
        d.duration_s ? ` <span class="muted">· ${esc(t("sim.took", { s: d.duration_s }))}</span>` : ""}</span>${
        d.detail ? `<span class="sim-detail">${esc(d.detail)}</span>` : ""}</span></button></li>`;
}

function simChips(s) {
  return Object.entries(s.clusters || {}).map(([name, c]) => {
    const bits = [];
    if (c.prep) bits.push(t("sim.chip.prep." + c.prep));
    if (c.mode) bits.push(t("sim.chip.mode." + c.mode));
    return `<span class="chip">${esc(t("sim.chip.cluster", { name }))}: ${esc(bits.join(" · ") || "–")}</span>`;
  }).join(" ");
}

// "Why each host": the result so far, with the reason in words.
function simWhyRows(result, names) {
  return (result.why || []).map((r) => {
    // Worded like the host settings: "UPS-A AND UPS-B" / "UPS-A OR UPS-B".
    const joiner = ` ${t(r.policy === "any" ? "hosts.policyOr" : "hosts.policyAnd")} `;
    const fed = (r.feeds || []).map((f) => names.ups[f] || f).join(joiner) || "–";
    const res = r.result === "down"
      ? `<span class="pill crit">${esc(r.stage ? t("sim.result.down", { stage: r.stage }) : t("sim.result.downNoStage"))}</span>`
      : r.due
        ? `<span class="pill warn">${esc(t("sim.result.due"))}</span>`
        : `<span class="pill ok">${esc(t("sim.result.stays"))}</span>`;
    let why = r.reason || "";
    if (r.result !== "down" && !r.due) {
      const waiting = (r.waiting || []).map((w) =>
        t("sim.waitingOne", { ups: names.ups[w.ups] || w.ups, state: t("sim.state." + w.state) }));
      why = waiting.length
        ? t(r.policy === "any" ? "sim.waitingAny" : "sim.waitingAll", { list: waiting.join(", ") })
        : t("sim.result.noFeed");
    }
    return `<tr><td>${esc(r.name)}${r.this_host ? " ★" : ""}</td>
      <td>${esc(fed)}</td>
      <td>${res}</td><td class="muted">${esc(why)}</td></tr>`;
  }).join("");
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

// Mount a player into ``root``. ``opts.replay``: a recorded outage (real clock, from
// ``opts.start``, epoch seconds). Returns {destroy()} so the caller can drop it again.
function mountOutagePlayer(root, result, opts = {}) {
  const names = simNames(result);
  const steps = result.steps || [];
  root.innerHTML = `
    <div class="sim-player">
      <div class="sim-warnings"></div>
      <svg class="topo sim" width="100%"></svg>
      <div class="sim-chips"></div>
      <div class="sim-controls">
        <button type="button" class="btn-ghost btn-sm sim-play">${svgIcon("i-play")} ${esc(t("sim.play"))}</button>
        <span class="sim-speed" role="group" aria-label="${esc(t("sim.speed"))}">
          ${[1, 2, 4].map((x) => `<button type="button" class="btn-ghost btn-sm" data-speed="${x}">${x}×</button>`).join("")}
        </span>
        <input type="range" class="sim-scrub" min="0" max="${Math.max(0, steps.length - 1)}" value="0"
          aria-label="${esc(t("sim.scrub"))}">
        <span class="sim-clock"></span>
      </div>
      <ol class="sim-steps"></ol>
      <h4>${esc(t("sim.why.title"))}</h4>
      <div class="table-wrap"><table class="sim-why">
        <thead><tr><th>${esc(t("sim.why.host"))}</th><th>${esc(t("sim.why.feeds"))}</th>
          <th>${esc(t("sim.why.result"))}</th><th>${esc(t("sim.why.reason"))}</th></tr></thead>
        <tbody></tbody></table></div>
      ${opts.note ? `<p class="help">${esc(opts.note)}</p>` : ""}
    </div>`;
  const $q = (sel) => root.querySelector(sel);
  const svg = $q("svg.topo"), list = $q(".sim-steps"), scrub = $q(".sim-scrub");
  const playBtn = $q(".sim-play"), clock = $q(".sim-clock");
  let idx = 0, timer = null, speed = 1;

  const warnings = result.warnings || [];
  $q(".sim-warnings").innerHTML = warnings.map((w) =>
    `<div class="callout ${w.kind === "uninspected" ? "info" : "warn"}">${esc(simWarningText(w, names))}</div>`).join("");

  list.innerHTML = steps.map((s, i) => simStepItem(s, i, names, opts, false, false)).join("");

  const feeds = {};
  (result.hosts || []).forEach((h) => { feeds[h.key] = h.feeds || []; });
  const upsNodes = (result.ups || []).map((u) => ({ id: u.id, name: u.name }));
  const hostNodes = (result.hosts || []).map((h) => ({
    key: h.key, name: h.name, this_host: h.this_host, site: h.site, ups_ids: h.feeds || [],
  }));

  function show(i) {
    idx = Math.max(0, Math.min(steps.length - 1, i));
    const s = steps[idx];
    if (!s) return;
    drawTopology(svg, upsNodes, hostNodes, null, s);
    $q(".sim-chips").innerHTML = simChips(s);
    scrub.value = idx;
    clock.textContent = simOffset(s.t, opts);
    list.querySelectorAll(".sim-step").forEach((b) => {
      const n = Number(b.dataset.i);
      b.classList.toggle("is-current", n === idx);
      b.classList.toggle("is-past", n < idx);
    });
    // Keep the current step in view inside the list — by scrolling the list only, never
    // the page, so clicking a step or dragging the scrubber does not make the page jump.
    const cur = list.querySelector(`.sim-step[data-i="${idx}"]`);
    if (cur) {
      const lr = list.getBoundingClientRect(), cr = cur.getBoundingClientRect();
      if (cr.top < lr.top) list.scrollTop -= lr.top - cr.top;
      else if (cr.bottom > lr.bottom) list.scrollTop += cr.bottom - lr.bottom;
    }
  }

  function stop() {
    if (timer) clearInterval(timer);
    timer = null;
    playBtn.innerHTML = `${svgIcon("i-play")} ${esc(t("sim.play"))}`;
  }
  function play() {
    if (idx >= steps.length - 1) show(0);
    playBtn.innerHTML = `${svgIcon("i-pause")} ${esc(t("sim.pause"))}`;
    timer = setInterval(() => {
      if (idx >= steps.length - 1) { stop(); return; }
      show(idx + 1);
    }, 1400 / speed);
  }
  playBtn.onclick = () => (timer ? stop() : play());
  root.querySelectorAll("[data-speed]").forEach((b) => {
    b.onclick = () => {
      speed = Number(b.dataset.speed);
      root.querySelectorAll("[data-speed]").forEach((x) => x.classList.toggle("is-active", x === b));
      if (timer) { stop(); play(); }
    };
  });
  root.querySelector('[data-speed="1"]').classList.add("is-active");
  scrub.oninput = () => { stop(); show(Number(scrub.value)); };
  list.onclick = (e) => {
    const b = e.target.closest(".sim-step");
    if (b) { stop(); show(Number(b.dataset.i)); }
  };

  $q(".sim-why tbody").innerHTML = simWhyRows(result, names);

  show(0);
  return { destroy() { stop(); root.innerHTML = ""; } };
}

// --- Simulation tab: an interactive, time-driven simulation (#58) ----------------------
// The server runs the real engine in a sandbox (app/simulate.py); this view only holds a
// session id, sends UPS changes and lets simulated time run. Everything shown comes back
// from the engine itself, so it is the event log a real outage would write.
const SIM_STATES = ["mains", "battery", "low", "lost"];
const sim = {
  sid: null, states: {}, running: false, speed: 60, busy: false, timer: null,
  result: null, pinned: null,   // pinned: index of a past step being looked at, or null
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
  if ($("simRunBtn")) $("simRunBtn").disabled = !ups.length;
  if (!ups.length) {
    box.innerHTML = `<p class="help">${esc(t("sim.empty"))}</p>`;
    return;
  }
  const reads = (sim.result && sim.result.readings) || {};
  box.innerHTML = ups.map((u) => {
    const cur = sim.states[u.id] || "mains";
    const r = reads[u.id] && reads[u.id].runtime_min;
    return `<div class="sim-ups"><span class="sim-ups-name">${esc(u.name || u.id)}${
      sim.sid && r != null ? ` <span class="muted">· ${esc(t("sim.runtimeLeft", { min: r }))}</span>` : ""}</span>
      <div class="hseg" role="group">${SIM_STATES.map((st) =>
        `<button type="button" class="hseg-btn${cur === st ? " active" : ""}" data-ups="${esc(u.id)}" data-st="${st}">${esc(t("sim.state." + st))}</button>`).join("")}</div></div>`;
  }).join("");
  box.onclick = (e) => {
    const b = e.target.closest("[data-st]");
    if (b) simSetStates({ [b.dataset.ups]: b.dataset.st });
  };
}

function simPresets() {
  const ups = simUpsList();
  const presets = [{ label: t("sim.preset.all"), set: Object.fromEntries(ups.map((u) => [u.id, "battery"])) }];
  const sites = {};
  ((lastStatus && lastStatus.hosts) || []).forEach((h) => {
    if (!h.site) return;
    sites[h.site] = sites[h.site] || new Set();
    (h.feeds || []).forEach((f) => sites[h.site].add(f.id));
  });
  Object.keys(sites).sort().forEach((site) => presets.push({
    label: t("sim.preset.site", { site }),
    set: Object.fromEntries(ups.map((u) => [u.id, sites[site].has(u.id) ? "battery" : "mains"])),
  }));
  if (ups.length) presets.push({ label: t("sim.preset.lostOne"), set: { [ups[0].id]: "lost" } });
  presets.push({ label: t("sim.preset.none"), set: Object.fromEntries(ups.map((u) => [u.id, "mains"])) });
  $("simPresets").innerHTML = presets.map((p, i) =>
    `<button type="button" class="btn-ghost btn-sm" data-preset="${i}">${esc(p.label)}</button>`).join("");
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
  ["simSteps", "simChips", "simWhy", "simWarnings"].forEach((id) => { if ($(id)) $(id).innerHTML = ""; });
  if ($("simTopo")) $("simTopo").innerHTML = "";
  if ($("simClock")) $("simClock").textContent = "T+0:00";
  if ($("simBackLive")) $("simBackLive").hidden = true;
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
  $("simPauseBtn").innerHTML = sim.running
    ? `${svgIcon("i-pause")} ${esc(t("sim.pause"))}` : `${svgIcon("i-play")} ${esc(t("sim.resume"))}`;
  document.querySelectorAll("#simRate [data-speed]").forEach((b) =>
    b.classList.toggle("active", Number(b.dataset.speed) === sim.speed));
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
  const names = simNames(r);
  const steps = r.steps || [];
  const idx = sim.pinned != null && sim.pinned < steps.length ? sim.pinned : steps.length - 1;
  const s = steps[idx];
  const list = $("simSteps");
  const nearBottom = list.scrollTop + list.clientHeight >= list.scrollHeight - 30;
  list.innerHTML = steps.map((st, i) => simStepItem(st, i, names, {}, i === idx, i < idx)).join("");
  if (sim.pinned == null && nearBottom) list.scrollTop = list.scrollHeight;
  $("simBackLive").hidden = sim.pinned == null;
  $("simWarnings").innerHTML = (r.warnings || []).map((w) =>
    `<div class="callout ${w.kind === "uninspected" ? "info" : "warn"}">${esc(simWarningText(w, names))}</div>`).join("");
  if (s) {
    const hostNodes = (r.hosts || []).map((h) => ({
      key: h.key, name: h.name, this_host: h.this_host, site: h.site, ups_ids: h.feeds || [],
    }));
    drawTopology($("simTopo"), (r.ups || []).map((u) => ({ id: u.id, name: u.name })), hostNodes, null, s);
    $("simChips").innerHTML = simChips(s);
  }
  $("simWhy").innerHTML = simWhyRows(r, names);
}

function simMount() {
  if (!$("simScenario")) return;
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
  $("simSteps").onclick = (e) => {
    const b = e.target.closest(".sim-step");
    if (!b) return;
    sim.pinned = Number(b.dataset.i);
    simRender();
  };
  $("simBackLive").onclick = () => { sim.pinned = null; simRender(); };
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
