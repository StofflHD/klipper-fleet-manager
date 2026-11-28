"use strict";
// Klipper Fleet Manager - web UI. Live data arrives over /ws, everything else is REST.
// All printer data is put into the page with textContent (never innerHTML).

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];

const state = {
  printers: new Map(), // id -> printer from the server
  order: [],
  filter: "all",
  detail: null, // id of the open detail dialog
  tab: "control",
  status: {},
  noCam: new Set(), // printers whose webcam answered 404
};

// --- helpers -------------------------------------------------------------

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "X-Requested-With": "kfm", ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
    init.method = init.method || "POST";
  }
  const res = await fetch(path, init);
  if (res.status === 401) { location.replace("/login"); throw new Error("not logged in"); }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw new Error((body && (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail))) || res.statusText);
  return body;
}

function toast(msg, kind = "") {
  const el = h("div", { class: `toast ${kind}`, text: msg });
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "err" ? 8000 : 4000);
}

async function run(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) toast(okMsg, "ok");
    return r;
  } catch (e) {
    toast(e.message, "err");
    return undefined;
  }
}

function ask(title, text, yesLabel, danger = false) {
  const d = $("#ask-dialog");
  $("#ask-title").textContent = title;
  $("#ask-text").textContent = text;
  const yes = $("#ask-yes");
  yes.textContent = yesLabel || "OK";
  yes.classList.toggle("danger", danger);
  d.showModal();
  return new Promise((resolve) => d.addEventListener("close", () => resolve(d.returnValue === "yes"), { once: true }));
}

const fmtDur = (s) => {
  if (s == null || !isFinite(s)) return "–";
  s = Math.round(s);
  const d = Math.floor(s / 86400), hh = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${hh}h`;
  if (hh) return `${hh}h ${String(m).padStart(2, "0")}m`;
  return `${m}m ${String(s % 60).padStart(2, "0")}s`;
};
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString(I18N.locale, { dateStyle: "short", timeStyle: "short" }) : "–";
const fmtClock = (ts) => new Date(ts * 1000).toLocaleTimeString(I18N.locale, { hour: "2-digit", minute: "2-digit" });
const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} kB`;
const fmtFil = (mm) => mm == null ? "–" : mm >= 1000 ? `${(mm / 1000).toFixed(2)} m` : `${Math.round(mm)} mm`;
const fmtTemp = (h) => h ? `${h.temp?.toFixed(1) ?? "–"}° / ${h.target ? Math.round(h.target) + "°" : t("temp.off")}` : "–";
const baseName = (p) => (p || "").split("/").pop();

// state -> [label key, css class, group for the filter]
const STATES = {
  printing: ["state.printing", "accent", "active"],
  paused: ["state.paused", "warn", "active"],
  standby: ["state.standby", "ok", "idle"],
  complete: ["state.complete", "ok", "idle"],
  cancelled: ["state.cancelled", "muted", "idle"],
  error: ["state.error", "err", "problem"],
  shutdown: ["state.shutdown", "err", "problem"],
  startup: ["state.startup", "warn", "problem"],
  offline: ["state.offline", "muted", "problem"],
  connecting: ["state.connecting", "muted", "problem"],
};
const stateOf = (p) => STATES[p.status.state] || [p.status.state, "muted", "problem"];
const isActive = (p) => ["printing", "paused"].includes(p.status.state);

// --- live connection -------------------------------------------------------

let ws, wsRetry = 1000;
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { wsRetry = 1000; $("#notice").textContent = state.status.demo ? t("notice.demo") : ""; };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "printers") {
      state.printers = new Map(msg.data.map((p) => [p.id, p]));
      state.order = msg.data.map((p) => p.id);
      renderAll();
    } else if (msg.type === "printer") {
      const known = state.printers.has(msg.data.id);
      state.printers.set(msg.data.id, msg.data);
      if (!known) state.order.push(msg.data.id);
      renderCard(msg.data);
      renderSummary();
      if (state.detail === msg.data.id) renderDetail();
    } else if (msg.type === "reload") {
      reloadPrinters();
    }
  };
  ws.onclose = (ev) => {
    if (ev.code === 4401) { location.replace("/login"); return; }
    $("#notice").textContent = t("notice.reconnecting");
    setTimeout(connect, wsRetry);
    wsRetry = Math.min(wsRetry * 2, 15000);
  };
}

async function reloadPrinters() {
  const list = await api("/api/printers");
  state.printers = new Map(list.map((p) => [p.id, p]));
  state.order = list.map((p) => p.id);
  renderAll();
}

// --- overview ----------------------------------------------------------------

function renderAll() {
  const grid = $("#grid");
  const ids = new Set(state.order);
  $$(".card", grid).forEach((c) => { if (!ids.has(+c.dataset.id)) c.remove(); });
  for (const id of state.order) renderCard(state.printers.get(id));
  // keep DOM order = configured order
  for (const id of state.order) {
    const c = grid.querySelector(`.card[data-id="${id}"]`);
    if (c) grid.append(c);
  }
  $("#empty").hidden = state.order.length > 0;
  renderSummary();
  if (state.detail && !state.printers.has(state.detail)) $("#detail-dialog").close();
}

function renderSummary() {
  const counts = { active: 0, idle: 0, problem: 0 };
  let next = null;
  for (const p of state.printers.values()) {
    counts[stateOf(p)[2]]++;
    if (p.status.state === "printing" && p.eta != null && (next == null || p.eta < next.eta)) next = p;
  }
  const tile = (v, label, cls = "", filter = null) => h("button", {
    class: `tile ${cls}`, dataset: filter ? { filter } : {}, onclick: filter ? () => setFilter(filter) : null,
  }, h("span", { class: "v", text: v }), h("span", { class: "l", text: label }));
  $("#summary").replaceChildren(
    tile(state.printers.size, t("summary.printers"), "", "all"),
    tile(counts.active, t("summary.active"), "accent", "active"),
    tile(counts.idle, t("summary.idle"), "ok", "idle"),
    tile(counts.problem, t("summary.problem"), counts.problem ? "err" : "", "problem"),
    tile(next ? fmtDur(next.eta) : "–", next ? t("summary.next_done", { name: next.name }) : t("summary.none_printing")),
  );
  $("#btn-pause-all").disabled = !counts.active;
  $("#btn-estop-all").disabled = ![...state.printers.values()].some((p) => p.online);
}

function setFilter(f) {
  state.filter = f;
  $$("#filter button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.filter === f)));
  for (const p of state.printers.values()) applyFilter(p);
}

function applyFilter(p) {
  const card = $(`#grid .card[data-id="${p.id}"]`);
  if (card) card.hidden = state.filter !== "all" && stateOf(p)[2] !== state.filter;
}

function camSrc(p) {
  return `/api/printers/${p.id}/webcam?t=${Date.now()}`;
}

function buildCard(p) {
  const card = h("article", { class: "card", dataset: { id: p.id } },
    h("div", { class: "card-head" },
      h("h3", { class: "card-name" }),
      h("span", { class: "badge" })),
    h("div", { class: "media", onclick: () => openDetail(p.id) },
      h("img", { class: "cam", alt: "", loading: "lazy" }),
      h("div", { class: "media-empty" }),
      h("div", { class: "media-progress" }, h("span"))),
    h("div", { class: "card-body" },
      h("div", { class: "file" }),
      h("div", { class: "meter" }, h("span")),
      h("dl", { class: "facts" })),
    h("div", { class: "card-actions" }));
  // webcam: preload, then swap - no flicker; 404 = no camera -> thumbnail instead
  const img = $(".cam", card);
  img.addEventListener("error", () => { state.noCam.add(p.id); img.hidden = true; renderCard(state.printers.get(p.id)); });
  return card;
}

function fact(label, value, cls = "") {
  return [h("dt", { text: label }), h("dd", { class: cls, text: value })];
}

function renderCard(p) {
  if (!p) return;
  const grid = $("#grid");
  let card = grid.querySelector(`.card[data-id="${p.id}"]`);
  if (!card) { card = buildCard(p); grid.append(card); $("#empty").hidden = true; }
  const [labelKey, cls] = stateOf(p);
  const st = p.status;
  card.className = `card s-${st.state}`;
  $(".card-name", card).textContent = p.name;
  const badge = $(".badge", card);
  badge.textContent = t(labelKey);
  badge.className = `badge ${cls}`;

  // media: webcam > thumbnail of the current file > placeholder
  const img = $(".cam", card), empty = $(".media-empty", card);
  const thumb = p.meta?.thumbnail && p.status.filename;
  if (p.online && !state.noCam.has(p.id)) {
    img.hidden = false;
    empty.hidden = true;
    if (!img.dataset.loaded) { img.dataset.loaded = "1"; img.src = camSrc(p); }
  } else if (p.online && thumb) {
    img.hidden = false;
    empty.hidden = true;
    const src = `/api/printers/${p.id}/thumbnail?filename=${encodeURIComponent(p.status.filename)}`;
    if (img.getAttribute("src") !== src) img.src = src;
  } else {
    img.hidden = true;
    empty.hidden = false;
    empty.textContent = p.online ? t("card.no_cam") : t("state.offline");
  }
  const pct = Math.round((st.progress || 0) * 1000) / 10;
  const active = isActive(p);
  $(".media-progress", card).hidden = !active;
  $(".media-progress span", card).style.width = `${pct}%`;

  $(".file", card).textContent = st.filename ? baseName(st.filename) : (p.online ? (st.message || t("card.no_job")) : (p.error || ""));
  $(".file", card).title = st.filename || "";
  $(".meter", card).hidden = !active && st.state !== "complete";
  $(".meter span", card).style.width = `${st.state === "complete" ? 100 : pct}%`;

  const facts = [];
  if (active) {
    facts.push(fact(t("card.progress"), `${pct.toFixed(1)} %` + (st.layers ? ` · ${t("card.layer", { n: st.layer ?? "?", total: st.layers })}` : "")));
    facts.push(fact(t("card.elapsed"), fmtDur(st.print_duration)));
    facts.push(fact(t("card.remaining"), p.eta != null ? `${fmtDur(p.eta)} · ${fmtClock(Date.now() / 1000 + p.eta)}` : "–"));
  }
  if (p.online && st.heaters) {
    facts.push(fact(t("temp.extruder"), fmtTemp(st.heaters.extruder), st.heaters.extruder?.target ? "hot" : ""));
    facts.push(fact(t("temp.bed"), fmtTemp(st.heaters.heater_bed), st.heaters.heater_bed?.target ? "hot" : ""));
  }
  if (!p.online && p.last_seen) facts.push(fact(t("card.last_seen"), fmtTime(p.last_seen)));
  if (["error", "shutdown"].includes(st.state) && st.message) facts.push(fact(t("card.message"), st.message, "err wide"));
  $(".facts", card).replaceChildren(...facts.flat());

  const btn = (key, onclick, extra = "") => h("button", { class: extra, text: t(key), onclick });
  const actions = [];
  if (st.state === "printing") actions.push(btn("act.pause", () => doAction(p.id, "pause")));
  if (st.state === "paused") actions.push(btn("act.resume", () => doAction(p.id, "resume"), "primary"));
  if (active) actions.push(btn("act.cancel", () => doAction(p.id, "cancel"), "danger"));
  if (["error", "shutdown"].includes(st.state)) actions.push(btn("act.firmware_restart", () => doAction(p.id, "firmware_restart"), "primary"));
  if (p.online && !active && !["error", "shutdown"].includes(st.state)) actions.push(btn("card.start", () => openDetail(p.id, "files")));
  actions.push(h("span", { class: "spacer" }));
  actions.push(h("a", { class: "button-link subtle", href: p.web_ui, target: "_blank", rel: "noopener", text: "Fluidd ↗" }));
  actions.push(btn("card.details", () => openDetail(p.id)));
  $(".card-actions", card).replaceChildren(...actions);
  applyFilter(p);
}

// webcams refresh in the background; only visible cards, one image at a time per card
const CAM_INTERVAL = 4000;
setInterval(() => {
  if (document.hidden) return;
  for (const card of $$("#grid .card")) {
    const p = state.printers.get(+card.dataset.id);
    if (!p || !p.online || state.noCam.has(p.id) || card.hidden) continue;
    const img = $(".cam", card);
    if (!img.dataset.loaded) continue;
    const pre = new Image();
    pre.onload = () => { img.src = pre.src; };
    pre.src = camSrc(p);
  }
}, CAM_INTERVAL);

// --- actions -------------------------------------------------------------------

const DANGER = { cancel: true, estop: true, firmware_restart: true };

async function doAction(id, name) {
  const p = state.printers.get(id);
  if (DANGER[name]) {
    const ok = await ask(t(`act.${name}`), t(`ask.${name}`, { name: p.name }), t(`act.${name}`), true);
    if (!ok) return;
  }
  await run(() => api(`/api/printers/${id}/action/${name}`, { method: "POST" }), t("toast.sent", { name: p.name }));
}

async function fleetAction(name) {
  const ids = [...state.printers.values()].filter((p) => (name === "pause" ? p.status.state === "printing" : p.online)).map((p) => p.id);
  if (!ids.length) return;
  const ok = await ask(t(`fleet.${name}_all`), t(`ask.fleet_${name}`, { count: ids.length }), t(`fleet.${name}_all`), true);
  if (!ok) return;
  const r = await run(() => api(`/api/fleet/action/${name}`, { json: { ids } }));
  if (!r) return;
  const failed = r.results.filter((x) => !x.ok);
  if (failed.length) toast(failed.map((x) => `${state.printers.get(x.id)?.name}: ${x.error}`).join("\n"), "err");
  else toast(t("toast.fleet_done", { count: ids.length }), "ok");
}

// --- detail dialog ---------------------------------------------------------------

let detailCamTimer = null;

function openDetail(id, tab = "control") {
  state.detail = id;
  const d = $("#detail-dialog");
  if (!d.open) d.showModal();
  selectTab(tab);
  renderDetail(true);
  clearInterval(detailCamTimer);
  const cam = $("#detail-cam");
  cam.hidden = false;
  cam.src = camSrc(state.printers.get(id));
  detailCamTimer = setInterval(() => {
    const p = state.printers.get(state.detail);
    if (!p || !p.online || state.noCam.has(p.id) || state.tab !== "control") return;
    const pre = new Image();
    pre.onload = () => { cam.src = pre.src; };
    pre.src = camSrc(p);
  }, 1500);
}

$("#detail-cam").addEventListener("error", (e) => { e.target.hidden = true; $("#detail-cam-none").hidden = false; });
$("#detail-cam").addEventListener("load", (e) => { e.target.hidden = false; $("#detail-cam-none").hidden = true; });

$("#detail-dialog").addEventListener("close", () => { state.detail = null; clearInterval(detailCamTimer); });

function selectTab(tab) {
  state.tab = tab;
  $$("#detail-dialog [role=tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  $$("#detail-dialog .tab").forEach((s) => { s.hidden = s.dataset.panel !== tab; });
  if (tab === "files") loadFiles();
  if (tab === "console") loadConsole();
  if (tab === "history") loadPrinterHistory();
}
$$("#detail-dialog [role=tab]").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));

function renderDetail(first = false) {
  const p = state.printers.get(state.detail);
  if (!p) return;
  const st = p.status;
  $("#detail-title").textContent = p.name;
  $("#detail-webui").href = p.web_ui;
  const [labelKey, cls] = stateOf(p);
  const lines = [h("span", { class: `badge ${cls}`, text: t(labelKey) })];
  if (st.filename) lines.push(h("div", { class: "file", text: st.filename }));
  if (isActive(p)) {
    const fill = h("span");
    fill.style.width = `${(st.progress || 0) * 100}%`; // CSSOM, a style attribute would hit the CSP
    lines.push(h("div", { class: "meter" }, fill));
    lines.push(h("div", { class: "muted", text: `${((st.progress || 0) * 100).toFixed(1)} % · ${t("card.elapsed")} ${fmtDur(st.print_duration)} · ${t("card.remaining")} ${fmtDur(p.eta)}` }));
  }
  if (st.message) lines.push(h("div", { class: ["error", "shutdown"].includes(st.state) ? "err" : "muted", text: st.message }));
  $("#detail-state").replaceChildren(...lines);
  const heaters = st.heaters || {};
  $("#d-ext").textContent = fmtTemp(heaters.extruder);
  $("#d-bed").textContent = fmtTemp(heaters.heater_bed);
  if (first) {
    $("#d-ext-target").value = heaters.extruder?.target || "";
    $("#d-bed-target").value = heaters.heater_bed?.target || "";
    $("#d-speed").value = Math.round((st.speed_factor ?? 1) * 100);
    $("#d-flow").value = Math.round((st.extrude_factor ?? 1) * 100);
  }
  const active = isActive(p);
  const on = p.online && !["error", "shutdown", "startup"].includes(st.state);
  const enable = { home: on && !active, pause: st.state === "printing", resume: st.state === "paused",
    cancel: active, firmware_restart: p.online, estop: p.online };
  $$("#detail-dialog [data-act]").forEach((b) => { b.disabled = !enable[b.dataset.act]; });
  $$("#detail-dialog [data-heater], #detail-dialog [data-heater-off], #detail-dialog [data-preset], #detail-dialog [data-factor]")
    .forEach((b) => { b.disabled = !on; });
  $("#console-input").disabled = !p.online;
  const info = p.info ? [p.info.hostname, p.info.klipper_version && `Klipper ${p.info.klipper_version}`,
    p.info.moonraker_version && `Moonraker ${p.info.moonraker_version}`].filter(Boolean).join(" · ") : "";
  $("#detail-info").textContent = [info, p.url].filter(Boolean).join(" · ");
}

$$("#detail-dialog [data-act]").forEach((b) => b.addEventListener("click", () => doAction(state.detail, b.dataset.act)));

async function setTemp(heater, target) {
  const id = state.detail;
  await run(() => api(`/api/printers/${id}/temperature`, { json: { heater, target } }),
    t("toast.temp", { heater: t(heater === "extruder" ? "temp.extruder" : "temp.bed"), target }));
}
$$("[data-heater]").forEach((b) => b.addEventListener("click", () => {
  const input = b.dataset.heater === "extruder" ? $("#d-ext-target") : $("#d-bed-target");
  const v = Number(input.value);
  if (input.value === "" || !(v >= 0)) { input.focus(); return; }
  setTemp(b.dataset.heater, v);
}));
$$("[data-heater-off]").forEach((b) => b.addEventListener("click", () => setTemp(b.dataset.heaterOff, 0)));
const PRESETS = { pla: [210, 60], petg: [240, 80], abs: [255, 105] };
$$("[data-preset]").forEach((b) => b.addEventListener("click", async () => {
  const [e, bed] = PRESETS[b.dataset.preset];
  $("#d-ext-target").value = e;
  $("#d-bed-target").value = bed;
  await setTemp("heater_bed", bed);
  await setTemp("extruder", e);
}));
$$("[data-factor]").forEach((b) => b.addEventListener("click", () => {
  const kind = b.dataset.factor;
  const percent = Number((kind === "speed" ? $("#d-speed") : $("#d-flow")).value);
  run(() => api(`/api/printers/${state.detail}/factor`, { json: { kind, percent } }), t("toast.factor", { percent }));
}));

$("#detail-edit").addEventListener("click", () => openPrinterDialog(state.detail));

// files
let fileList = [];
async function loadFiles() {
  const id = state.detail;
  const tbody = $("#files");
  tbody.replaceChildren(h("tr", {}, h("td", { colspan: 5, class: "muted", text: t("loading") })));
  const list = await run(() => api(`/api/printers/${id}/files`));
  if (state.detail !== id) return;
  fileList = list || [];
  renderFiles();
}
function renderFiles() {
  const id = state.detail, p = state.printers.get(id);
  const q = $("#file-filter").value.trim().toLowerCase();
  const rows = fileList.filter((f) => !q || f.path.toLowerCase().includes(q)).map((f) => {
    const busy = p && isActive(p);
    const thumb = h("img", { class: "thumb", alt: "", loading: "lazy", src: `/api/printers/${id}/thumbnail?filename=${encodeURIComponent(f.path)}` });
    thumb.addEventListener("error", () => { thumb.style.visibility = "hidden"; });
    return h("tr", {},
      h("td", { class: "thumb-cell" }, thumb),
      h("td", { "data-label": t("history.file"), class: "fname", text: f.path }),
      h("td", { "data-label": t("files.size"), text: fmtSize(f.size) }),
      h("td", { "data-label": t("files.modified"), text: fmtTime(f.modified) }),
      h("td", { class: "actions" },
        h("button", { class: "primary", text: t("files.print"), disabled: busy || !p?.online, onclick: () => startPrint(id, f.path) }),
        h("button", { class: "danger", text: t("printer.delete"), onclick: () => deleteFile(id, f.path) })));
  });
  $("#files").replaceChildren(...(rows.length ? rows : [h("tr", {}, h("td", { colspan: 5, class: "muted", text: t("files.none") }))]));
}
$("#file-filter").addEventListener("input", renderFiles);
$("#file-reload").addEventListener("click", loadFiles);
$("#file-upload-here").addEventListener("click", () => openUpload([state.detail]));

async function startPrint(id, filename) {
  const p = state.printers.get(id);
  if (!await ask(t("files.print"), t("ask.print", { file: baseName(filename), name: p.name }), t("files.print"))) return;
  const r = await run(() => api(`/api/printers/${id}/print`, { json: { filename } }), t("toast.started", { name: p.name }));
  if (r) selectTab("control");
}
async function deleteFile(id, filename) {
  if (!await ask(t("printer.delete"), t("ask.delete_file", { file: filename }), t("printer.delete"), true)) return;
  if (await run(() => api(`/api/printers/${id}/files?filename=${encodeURIComponent(filename)}`, { method: "DELETE" }))) {
    fileList = fileList.filter((f) => f.path !== filename);
    renderFiles();
  }
}

// console
async function loadConsole() {
  const id = state.detail;
  const lines = await run(() => api(`/api/printers/${id}/console?count=200`));
  if (!lines || state.detail !== id) return;
  const pre = $("#console");
  pre.replaceChildren(...lines.map((l) => h("div", { class: `c-${l.type}` },
    h("span", { class: "c-time", text: new Date(l.time * 1000).toLocaleTimeString(I18N.locale) + " " }),
    (l.type === "command" ? "> " : "") + l.message)));
  pre.scrollTop = pre.scrollHeight;
}
const consoleHistory = [];
let consolePos = 0;
$("#console-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = $("#console-input"), script = input.value.trim();
  if (!script) return;
  consoleHistory.push(script);
  consolePos = consoleHistory.length;
  input.value = "";
  input.disabled = true;
  await run(() => api(`/api/printers/${state.detail}/gcode`, { json: { script } }));
  input.disabled = false;
  input.focus();
  loadConsole();
});
$("#console-input").addEventListener("keydown", (ev) => {
  if (ev.key === "ArrowUp" && consolePos > 0) { ev.target.value = consoleHistory[--consolePos]; ev.preventDefault(); }
  if (ev.key === "ArrowDown") { consolePos = Math.min(consolePos + 1, consoleHistory.length); ev.target.value = consoleHistory[consolePos] || ""; }
});
setInterval(() => { if (state.detail && state.tab === "console" && !document.hidden) loadConsole(); }, 3000);

// history
const STATUS_CLS = { completed: "ok", cancelled: "muted", error: "err", klippy_shutdown: "err", klippy_disconnect: "err", interrupted: "warn", in_progress: "accent" };
function historyRow(j, withPrinter) {
  return h("tr", {},
    withPrinter ? h("td", { "data-label": t("history.printer"), text: j.printer }) : null,
    h("td", { "data-label": t("history.file"), class: "fname", text: baseName(j.filename), title: j.filename }),
    h("td", { "data-label": t("history.status") }, h("span", { class: `badge ${STATUS_CLS[j.status] || "muted"}`, text: I18N.has(`job.${j.status}`) ? t(`job.${j.status}`) : j.status })),
    h("td", { "data-label": t("history.duration"), text: fmtDur(j.print_duration) }),
    h("td", { "data-label": t("history.filament"), text: fmtFil(j.filament_used) }),
    h("td", { "data-label": t("history.ended"), text: fmtTime(j.end_time) }));
}
async function loadPrinterHistory() {
  const id = state.detail;
  const jobs = await run(() => api(`/api/printers/${id}/history?limit=100`));
  if (!jobs || state.detail !== id) return;
  $("#p-history").replaceChildren(...(jobs.length ? jobs.map((j) => historyRow(j, false))
    : [h("tr", {}, h("td", { colspan: 5, class: "muted", text: t("history.none") }))]));
}
async function loadHistory() {
  const jobs = await run(() => api("/api/history?limit=15"));
  if (!jobs) return;
  $("#history").replaceChildren(...(jobs.length ? jobs.slice(0, 30).map((j) => historyRow(j, true))
    : [h("tr", {}, h("td", { colspan: 6, class: "muted", text: t("history.none") }))]));
}
$("#btn-history").addEventListener("click", loadHistory);

// --- add / edit printer ------------------------------------------------------------

let editing = null;
function openPrinterDialog(id = null) {
  editing = id;
  const f = $("#printer-form"), p = id ? state.printers.get(id) : null;
  f.reset();
  $("#printer-dialog-title").textContent = t(id ? "printer.edit" : "printer.add");
  f.name.value = p?.name || "";
  f.url.value = p?.url || "";
  f.webcam.value = p?.webcam || "";
  f.api_key.placeholder = p?.has_key ? t("printer.key_stored") : "";
  $("#printer-delete").hidden = !id;
  $("#printer-msg").textContent = "";
  $("#printer-msg").className = "muted";
  $("#printer-dialog").showModal();
}
function printerBody() {
  const f = $("#printer-form");
  const body = { name: f.name.value.trim(), url: f.url.value.trim(), webcam: f.webcam.value.trim() };
  // empty key field when editing = keep the stored key
  if (f.api_key.value || !editing) body.api_key = f.api_key.value;
  return body;
}
$("#printer-test").addEventListener("click", async () => {
  const msg = $("#printer-msg");
  const f = $("#printer-form");
  if (!f.url.value.trim()) { f.url.focus(); return; }
  msg.textContent = t("printer.testing");
  msg.className = "muted";
  try {
    const body = { ...printerBody(), name: printerBody().name || "test" };
    if (editing && !f.api_key.value) delete body.api_key;
    const r = await api("/api/printers/test", { json: body });
    if (r.ok) {
      msg.textContent = t("printer.test_ok", { host: r.info.hostname || "?", state: r.info.klippy_state || "?", version: r.info.moonraker_version || "?" });
      msg.className = "ok";
    } else {
      msg.textContent = r.error;
      msg.className = "err";
    }
  } catch (e) { msg.textContent = e.message; msg.className = "err"; }
});
$("#printer-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const msg = $("#printer-msg");
  try {
    if (editing) await api(`/api/printers/${editing}`, { method: "PUT", json: printerBody() });
    else await api("/api/printers", { json: printerBody() });
    $("#printer-dialog").close();
    toast(t("toast.saved"), "ok");
  } catch (e) { msg.textContent = e.message; msg.className = "err"; }
});
$("#printer-delete").addEventListener("click", async () => {
  const p = state.printers.get(editing);
  $("#printer-dialog").close();
  if (!await ask(t("printer.delete"), t("ask.delete_printer", { name: p.name }), t("printer.delete"), true)) return;
  if (await run(() => api(`/api/printers/${editing}`, { method: "DELETE" }), t("toast.deleted"))) {
    if (state.detail === editing) $("#detail-dialog").close();
  }
});
$("#btn-add").addEventListener("click", () => openPrinterDialog());
$("#btn-add-empty").addEventListener("click", () => openPrinterDialog());

// --- upload --------------------------------------------------------------------------

function openUpload(preselect = null) {
  const f = $("#upload-form");
  f.reset();
  $("#upload-name").textContent = "";
  $("#upload-results").replaceChildren();
  $("#upload-progress").hidden = true;
  $("#upload-submit").disabled = false;
  const boxes = state.order.map((id) => state.printers.get(id)).map((p) => {
    const [labelKey, cls] = stateOf(p);
    const checked = preselect ? preselect.includes(p.id) : p.online && !isActive(p);
    return h("label", { class: "check target" },
      h("input", { type: "checkbox", value: p.id, checked, disabled: !p.online }),
      h("span", { text: p.name }), h("span", { class: `badge ${cls}`, text: t(labelKey) }));
  });
  $("#upload-targets").replaceChildren(...boxes);
  $("#upload-dialog").showModal();
}
$("#btn-upload").addEventListener("click", () => openUpload());
$("#upload-form").file.addEventListener("change", (e) => { $("#upload-name").textContent = e.target.files[0]?.name || ""; });
const drop = $("#drop");
["dragenter", "dragover"].forEach((n) => drop.addEventListener(n, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((n) => drop.addEventListener(n, () => drop.classList.remove("over")));
drop.addEventListener("drop", (e) => {
  e.preventDefault();
  if (e.dataTransfer.files.length) {
    $("#upload-form").file.files = e.dataTransfer.files;
    $("#upload-name").textContent = e.dataTransfer.files[0].name;
  }
});
$("#upload-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const f = ev.target, file = f.file.files[0];
  const ids = $$("#upload-targets input:checked").map((i) => i.value);
  if (!file) return;
  if (!ids.length) { toast(t("upload.no_target"), "err"); return; }
  if (file.size > (state.status.max_upload_mb || 1024) * 1024 * 1024) { toast(t("upload.too_big"), "err"); return; }
  const data = new FormData();
  data.append("file", file);
  data.append("printers", ids.join(","));
  data.append("start", f.start.checked ? "true" : "false");
  // XHR for the progress bar (fetch has no upload progress)
  const xhr = new XMLHttpRequest();
  const bar = $("#upload-progress"), results = $("#upload-results");
  bar.hidden = false; bar.value = 0; bar.removeAttribute("value");
  results.replaceChildren(h("li", { class: "muted", text: t("upload.sending") }));
  $("#upload-submit").disabled = true;
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.value = (e.loaded / e.total) * 100; };
  xhr.upload.onload = () => { bar.removeAttribute("value"); results.replaceChildren(h("li", { class: "muted", text: t("upload.forwarding", { count: ids.length }) })); };
  xhr.onloadend = () => {
    bar.hidden = true;
    $("#upload-submit").disabled = false;
    let body = null;
    try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status !== 200 || !body) {
      results.replaceChildren(h("li", { class: "err", text: body?.detail || t("upload.failed", { status: xhr.status }) }));
      return;
    }
    results.replaceChildren(...body.results.map((r) => h("li", { class: r.ok ? "ok" : "err",
      text: `${state.printers.get(r.id)?.name || r.id}: ${r.ok ? (r.started ? t("upload.ok_started") : t("upload.ok")) + (r.note ? ` (${r.note})` : "") : r.error}` })));
    if (state.detail && state.tab === "files") loadFiles();
  };
  xhr.open("POST", "/api/upload");
  xhr.setRequestHeader("X-Requested-With", "kfm");
  xhr.send(data);
});

// --- header, menu, misc --------------------------------------------------------------

$$("#filter button").forEach((b) => b.addEventListener("click", () => setFilter(b.dataset.filter)));
$("#btn-pause-all").addEventListener("click", () => fleetAction("pause"));
$("#btn-estop-all").addEventListener("click", () => fleetAction("estop"));

$$("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

const menu = $("#menu-panel"), toggle = $("#menu-toggle");
toggle.addEventListener("click", (e) => {
  e.stopPropagation();
  menu.hidden = !menu.hidden;
  toggle.setAttribute("aria-expanded", String(!menu.hidden));
});
document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target)) { menu.hidden = true; toggle.setAttribute("aria-expanded", "false"); } });

function markTheme() {
  let cur = "";
  try { cur = localStorage.getItem("kfm-theme") || ""; } catch { /* blocked */ }
  $$("[data-theme-choice]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.themeChoice === cur)));
}
$$("[data-theme-choice]").forEach((b) => b.addEventListener("click", () => {
  const v = b.dataset.themeChoice;
  try { v ? localStorage.setItem("kfm-theme", v) : localStorage.removeItem("kfm-theme"); } catch { /* blocked */ }
  if (v) document.documentElement.dataset.theme = v; else delete document.documentElement.dataset.theme;
  markTheme();
}));

$("#btn-logout").addEventListener("click", async () => { await api("/api/logout", { method: "POST" }); location.replace("/login"); });
$("#btn-password").addEventListener("click", () => { $("#pw-form").reset(); $("#pw-msg").textContent = ""; $("#pw-dialog").showModal(); });
$("#pw-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target, msg = $("#pw-msg");
  if (f.new.value !== f.repeat.value) { msg.textContent = t("pw.mismatch"); msg.className = "err"; return; }
  try {
    await api("/api/password", { json: { current: f.current.value, new: f.new.value } });
    $("#pw-dialog").close();
    toast(t("pw.changed"), "ok");
  } catch (e) { msg.textContent = e.message; msg.className = "err"; }
});

// relative times / ETAs tick without new data
setInterval(() => { if (!document.hidden) for (const p of state.printers.values()) if (isActive(p)) renderCard(p); }, 30000);

I18N.ready.then(async () => {
  markTheme();
  $("#menu-langs").replaceChildren(...Object.entries(I18N.languages).map(([code, name]) =>
    h("button", { role: "menuitemradio", "aria-checked": String(code === I18N.lang), text: name, onclick: () => I18N.set(code) })));
  state.status = await api("/api/status");
  $("#version").textContent = `KFM ${state.status.version}`;
  $("#menu-user").textContent = state.status.user ? t("menu.user", { user: state.status.user }) : "";
  $("#menu-account").hidden = !state.status.auth_enabled;
  if (state.status.demo) $("#notice").textContent = t("notice.demo");
  connect();
  loadHistory();
  setInterval(() => { if (!document.hidden) loadHistory(); }, 60000);
});
