"use strict";
// KellerLicht Oberfläche: Views (Fixtures, Makros, Layouts), Executor-Leiste, Commandbox.

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
};
const COLORS = ["", "#e74c3c", "#e67e22", "#f1c40f", "#2ecc71", "#1abc9c", "#3498db", "#9b59b6", "#e84393", "#95a5a6"];
const KIND_NAMES = { group: "Gruppe", preset: "Preset", macro: "Makro", command: "Befehl",
                     executor: "Executor-Taste", sequence: "Sequenz (Go)", speed: "Tempo eintippen (BPM)", label: "Beschriftung" };
const FN_NAMES = { go: "Go+", goback: "Go−", off: "Off", toggle: "Toggle", temp: "Temp",
                   flash: "Flash", swap: "Swap", top: "Top", goto: "Goto Cue" };

let ws, state = null, ui = { layouts: [], views: [], macros: [], exec_functions: [] };
const startView = new URLSearchParams(location.search).get("view") || localStorage.getItem("kl.view");
const WINDOWS = { running: "Laufende Cues", sequences: "Sequenzen" };   // keine Views der Show, siehe running.js und sequences.js
let currentView = WINDOWS[startView] ? startView : +startView || 1;
let outputs = {};   // Zustand der DMX-Ausgänge, angezeigt in settings.js
let editing = false, hist = [], histPos = 0;

// ------------------------------------------------------------------ Verbindung
function connect() {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.addEventListener("open", () => { $("conn").textContent = "verbunden"; });
  ws.addEventListener("close", () => { $("conn").textContent = "getrennt – neuer Versuch …"; setTimeout(connect, 1500);
    fetch("/api/remote").then(r => { if (r.status === 401) location.reload(); }).catch(() => {});   // Anmeldung abgelaufen
  });
  ws.addEventListener("message", (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "ui" || m.type.startsWith("midi")) window.dispatchEvent(new CustomEvent("kl-midi", { detail: m }));
    if (m.type === "state") { state = m.state; renderState(); window.dispatchEvent(new CustomEvent("kl-state")); }
    else if (m.type === "ui") { ui = m.ui; renderViews(); renderMain(true); window.dispatchEvent(new CustomEvent("kl-ui", { detail: ui })); }
    else if (m.type === "usb") {
      outputs = m.outputs;
      const usb = [["USB-DMX", outputs.usb], ["FX5", outputs.fx5]].filter(([, o]) => o);
      $("usb").textContent = usb.map(([name, o]) => name + ": " + o.text).join(" · ");
      $("usb").classList.toggle("err", usb.some(([, o]) => !o.ok));
      if (window.renderOutputs) renderOutputs();
    }
    else if (m.type === "update") window.dispatchEvent(new CustomEvent("kl-update", { detail: m.update }));
    else if (m.type === "remote") window.dispatchEvent(new CustomEvent("kl-remote", { detail: m.status }));
    else if (m.type === "result") logLine(m);
    else if (m.type === "show" || m.type === "shows_changed") showMessage(m);
    else if (m.type === "history") { $("log").textContent = ""; m.history.forEach(logLine); }
  });
}
const send = (obj) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); };
const run = (line) => send({ cmd: line });

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: { "Content-Type": "application/json" },
                              body: body === undefined ? undefined : JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.ok === false) logLine({ cmd: method + " " + url, ok: false, msg: j.msg || r.statusText });
  return j;
}

function logLine(e) {
  const div = el("div");
  div.append(el("span", "c", e.cmd + "  ›  "), el("span", e.ok ? "ok" : "err", e.msg));
  $("log").append(div); $("log").scrollTop = 1e9;
}

// ------------------------------------------------------------------ Hilfen für Pool-Objekte
const groupOf = (n) => state && state.groups.find(g => String(g.number) === String(n));
const presetOf = (ref) => state && state.presets.find(p => `${p.type}.${p.number}` === String(ref));
const macroOf = (n) => ui.macros.find(m => String(m.number) === String(n));
const seqOf = (n) => state && state.sequences.find(s => String(s.number) === String(n));
const speedOf = (n) => state && state.speed_masters.find(m => String(m.number) === String(n));
const speedText = (m) => m.label === "Speed " + m.number ? m.label : `${m.number} ${m.label}`;
function mainSpeed() {      // der Speed Master, dem die meisten Sequenzen folgen
  const uses = {};
  let best = "1";
  for (const s of state ? state.sequences : []) {
    const n = String(s.speed_master || "");
    if (!n) continue;
    uses[n] = (uses[n] || 0) + 1;
    if (uses[n] > (uses[best] || 0)) best = n;
  }
  return best;
}
const execOf = (n) => state && state.executors.find(e => String(e.number) === String(n));
const groupSub = (g) => g.fixtures.length + " Fx" + (g.master < 100 ? ` · GM ${Math.round(g.master)} %` : "");   // GM = Groupmaster
const sameSet = (a, b) => a.length === b.length && a.every(x => b.includes(x));

function elementText(e) {
  if (e.label) return e.label;
  if (e.kind === "group") { const g = groupOf(e.ref); return g ? (g.label || "Gruppe " + g.number) : "Gruppe " + e.ref; }
  if (e.kind === "preset") { const p = presetOf(e.ref); return p ? (p.label || p.type_name + " " + p.number) : "Preset " + e.ref; }
  if (e.kind === "macro") { const m = macroOf(e.ref); return m && m.label ? m.label : "Makro " + e.ref; }
  if (e.kind === "sequence") { const s = seqOf(e.ref); return s && s.label ? s.label : "Seq " + e.ref; }
  if (e.kind === "speed") { const m = speedOf(e.ref); return m ? m.label : "Speed " + e.ref; }
  if (e.kind === "executor") { const x = execOf(e.ref); return x && x.label ? x.label : "Exec " + e.ref; }
  return e.ref;
}
function elementSub(e) {
  if (e.kind === "group") return "G " + e.ref;
  if (e.kind === "preset") return "P " + e.ref;
  if (e.kind === "macro") return "M " + e.ref;
  if (e.kind === "sequence") return "Seq " + e.ref;
  if (e.kind === "speed") { const m = speedOf(e.ref); return m ? m.bpm + " BPM" : "–"; }
  if (e.kind === "executor") { const x = execOf(e.ref); return "Exec " + e.ref + (x && x.buttons ? " · " + FN_NAMES[x.buttons[0]] : ""); }
  return "";
}
function elementState(e) {
  if (!state) return "";
  if (e.kind === "group") { const g = groupOf(e.ref); return g && state.selection.length && sameSet(g.fixtures, state.selection) ? "active" : ""; }
  if (e.kind === "sequence") { const s = seqOf(e.ref); return s && s.current !== null ? "on" : ""; }
  if (e.kind === "executor") { const x = execOf(e.ref); return x && x.current !== null && x.current !== undefined ? "on" : ""; }
  return "";
}
function pressElement(e, down) {
  if (e.kind === "executor") { send({ exec_button: { number: +e.ref, button: 1, down } }); return; }
  if (!down) return;
  if (e.kind === "speed") { tapSpeed(+e.ref); return; }
  if (e.kind === "group") run("Group " + e.ref);
  else if (e.kind === "preset") run("At Preset " + e.ref);
  else if (e.kind === "macro") run("Macro " + e.ref);
  else if (e.kind === "sequence") run("Go Sequence " + e.ref);
  else if (e.kind === "command" && e.ref) run(e.ref);
}
// Den Abstand misst der Browser, damit Verzögerungen im Netz das Tempo nicht verfälschen
const lastTap = {};
function tapSpeed(number) {
  const now = Date.now(), gap = lastTap[number] ? now - lastTap[number] : null;
  lastTap[number] = now;
  send({ speed_tap: { number, gap } });
}
function paint(tile, color) {
  tile.classList.toggle("colored", !!color);
  if (color) tile.style.setProperty("--c", color); else tile.style.removeProperty("--c");
}

// ------------------------------------------------------------------ Views
function viewOf(n) { return ui.views.find(v => v.number === n) || ui.views[0]; }

const STRIP_SLOTS = 16;   // feste Anzahl Kacheln in den Pool-Leisten unten

// Farbe, in der eine Sequenz gerade erscheint: Die laufende Cue geht vor, wie in grandMA3
function seqColor(s) {
  const cue = s.cues.find(c => c.number === s.current);
  return cue && cue.color || s.color || "";
}
// Alle Farben der Cues als Streifen. So ist eine Farbauswahl auch zu erkennen, wenn sie aus ist.
function cueStripes(s) {
  const colors = [...new Set(s.cues.map(c => c.color).filter(Boolean))], part = 100 / colors.length;
  return colors.length ? "linear-gradient(to right, " + colors.map((c, i) => `${c} ${i * part}%, ${c} ${(i + 1) * part}%`).join(", ") + ")" : "";
}
function paintSeq(tile, s, own) {
  const color = own || (s ? seqColor(s) : ""), stripes = s ? cueStripes(s) : "", key = color + stripes;
  if ((tile.dataset.paint || "") === key) return;
  tile.dataset.paint = key;
  paint(tile, color);
  tile.classList.toggle("striped", !!stripes);
  tile.style.setProperty("--stripes", stripes);
}
function poolTile(no, title, opts = {}) {
  // Kachel wie im Pool einer Konsole: Nummer oben links, Name in der Mitte
  const t = el("div", "ptile" + (opts.cls ? " " + opts.cls : ""));
  t.append(el("span", "pno", no), el("span", "pname", title || ""));
  if (opts.sub) t.append(el("span", "psub", opts.sub));
  paint(t, opts.color);
  if (opts.seq) paintSeq(t, opts.seq);
  if (opts.onClick) t.addEventListener("click", opts.onClick);
  return t;
}
function stripSlots(numbers) {
  const max = Math.max(STRIP_SLOTS, ...numbers.map(n => n + 1));
  return Array.from({ length: max }, (_, i) => i + 1);
}

function renderViews() {
  $("seqbtn").classList.toggle("cur", currentView === "sequences");
  const box = $("views"); box.textContent = "";
  stripSlots(ui.views.map(v => v.number)).forEach(n => {
    const v = ui.views.find(x => x.number === n);
    if (v) box.append(poolTile(n, v.label || "View " + n, {
      cls: n === currentView ? "cur" : "", color: v.color,
      onClick: () => editing ? editView(v) : selectView(n) }));
    else box.append(poolTile(n, editing ? "+" : "", { cls: "free",
      onClick: () => editing && editView(null) }));
  });
  renderMacroStrip();
}
function renderMacroStrip() {
  const box = $("macrostrip"); box.textContent = "";
  stripSlots(ui.macros.map(m => m.number)).forEach(n => {
    const m = macroOf(n);
    box.append(poolTile(n, m ? (m.label || "Makro " + n) : (editing ? "+" : ""), {
      cls: m ? "" : "free", color: m && m.color,
      onClick: () => editing ? editMacro(n) : (m && run("Macro " + n)) }));
  });
}
function selectView(n) {
  currentView = n; localStorage.setItem("kl.view", n);
  renderViews(); renderMain(true);
}

let viewBefore = 1;
function toggleWindow(name) {      // noch einmal drücken führt zurück zur View davor
  if (currentView === name) { selectView(viewBefore); return; }
  if (!WINDOWS[currentView]) viewBefore = currentView;
  selectView(name);
}

let mainKey = "";
function renderMain(force) {
  if (!state) return;
  const v = WINDOWS[currentView] ? { main: currentView, label: WINDOWS[currentView] } : viewOf(currentView);
  if (!v) return;
  $("viewtitle").textContent = v.label || "";
  document.body.classList.toggle("v-playbacks", v.main === "playbacks");   // Fader sind dann im Fenster selbst
  document.body.classList.toggle("v-sequences", v.main === "sequences");
  const key = v.main + (editing ? ":e" : "");
  if (force || key !== mainKey) { $("view").textContent = ""; mainKey = key; }
  if (v.main === "fixtures") renderFixtures();
  else if (v.main === "macros") renderMacroPool();
  else if (v.main === "pools") renderPoolsView();
  else if (v.main === "playbacks") renderPlaybacks();
  else if (v.main === "sheet") renderSheet();
  else if (v.main === "grid") renderSelGrid();
  else if (v.main === "running" && window.renderRunningView) renderRunningView();
  else if (v.main === "sequences" && window.renderSequencesView) renderSequencesView();
  else if (v.main.startsWith("layout:")) renderLayout(+v.main.split(":")[1]);
}

// ------------------------------------------------------------------ Fixture-Ansicht
function lampColor(v) {
  const dim = (v.Dimmer || 0) / 100;
  const has = ("ColorAdd_R" in v) || ("ColorAdd_G" in v) || ("ColorAdd_B" in v);
  let r = has ? (v.ColorAdd_R || 0) : 100, g = has ? (v.ColorAdd_G || 0) : 100, b = has ? (v.ColorAdd_B || 0) : 100;
  const w = v.ColorAdd_W || 0, a = v.ColorAdd_RY || 0;
  r = Math.min(100, r + w + a); g = Math.min(100, g + w + a * 0.6); b = Math.min(100, b + w);
  const k = 2.55 * dim;
  return `rgb(${r * k | 0},${g * k | 0},${b * k | 0})`;
}
function renderFixtures() {
  const view = $("view");
  let lay = view.querySelector(".fixtures");
  if (!lay) { lay = el("div", "fixtures"); view.append(lay); }
  const fx = state.fixtures;
  if (!fx.length) {
    lay.textContent = "";
    lay.append(el("p", "hint", 'Noch keine Fixtures gepatcht. Beispiel: Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1'));
    return;
  }
  lay.querySelectorAll("p").forEach(p => p.remove());
  const existing = new Map([...lay.querySelectorAll(".fx")].map(e => [e.dataset.fid, e]));
  const wanted = new Set(fx.map(f => String(f.fid)));
  existing.forEach((e, k) => { if (!wanted.has(k)) e.remove(); });
  fx.forEach((f, i) => {
    let t = existing.get(String(f.fid));
    if (!t) {
      t = el("div", "fx"); t.dataset.fid = f.fid;
      t.innerHTML = '<div class="addr"></div><div class="id"></div><div class="type"></div><div class="lamp"></div><div class="bar"><i></i></div><div class="val"></div>';
      t.addEventListener("click", (ev) => onTile(f.fid, ev));
    }
    if (lay.children[i] !== t) lay.insertBefore(t, lay.children[i] || null);
    t.classList.toggle("sel", f.selected);
    t.querySelector(".id").textContent = f.fid;
    t.querySelector(".type").textContent = f.type;
    t.querySelector(".addr").textContent = f.address;
    t.querySelector(".lamp").style.background = lampColor(f.values);
    const d = f.values.Dimmer || 0;
    t.querySelector(".bar i").style.width = d + "%";
    const val = t.querySelector(".val");
    val.textContent = Math.round(d) + " %";
    val.classList.toggle("prog", Object.keys(f.programmer).length > 0);
  });
}
function onTile(fid, ev) {
  const sel = state ? state.selection : [];
  if (ev.shiftKey || ev.ctrlKey || ev.metaKey) {
    const ids = sel.includes(fid) ? sel.filter(x => x !== fid) : [...sel, fid];
    run(ids.length ? "Fixture " + ids.join(" + ") : "Clear");
  } else run("Fixture " + fid);
}

// ------------------------------------------------------------------ Makro-Pool
function renderMacroPool() {
  const view = $("view");
  let box = view.querySelector(".macros");
  if (!box) { box = el("div", "macros"); view.append(box); }
  box.textContent = "";
  const max = Math.max(24, ...ui.macros.map(m => m.number + (editing ? 6 : 0)));
  for (let n = 1; n <= max; n++) {
    const m = macroOf(n);
    if (!m && !editing) continue;
    box.append(poolTile(n, m ? (m.label || "Makro " + n) : "+", { cls: m ? "" : "free", color: m && m.color,
      sub: m ? m.lines.length + (m.lines.length === 1 ? " Zeile" : " Zeilen") : "",
      onClick: () => editing ? editMacro(n) : run("Macro " + n) }));
  }
  if (!ui.macros.length && !editing) box.append(el("p", "hint", "Noch keine Makros. Über „✎ Bearbeiten“ anlegen oder per Store Macro 1 \"Befehl; Befehl\"."));
}

// ------------------------------------------------------------------ Layout-Ansicht
function layoutOf(n) { return ui.layouts.find(l => l.number === n); }

function renderLayout(n) {
  const view = $("view");
  const L = layoutOf(n);
  if (!L) { view.textContent = ""; view.append(el("p", "hint", `Layout ${n} gibt es nicht (mehr).`)); return; }
  let grid = view.querySelector(".layout");
  if (!grid) {
    view.textContent = "";
    if (editing) {
      const head = el("div", "layouthead");
      const set = el("button", "", "Layout-Einstellungen");
      set.addEventListener("click", () => editLayoutSettings(L));
      head.append(set, el("span", "hint", "Leeres Feld anklicken: Element hinzufügen · Element ziehen: verschieben · Ecke ziehen: Größe"));
      view.append(head);
    }
    grid = el("div", "layout");
    grid.style.gridTemplateColumns = `repeat(${L.cols}, 1fr)`;
    grid.style.gridTemplateRows = `repeat(${L.rows}, minmax(22px, 1fr))`;
    view.append(grid);
    if (editing) {
      for (let y = 0; y < L.rows; y++) for (let x = 0; x < L.cols; x++) {
        const c = el("div", "cell");
        c.style.gridColumn = `${x + 1}`; c.style.gridRow = `${y + 1}`;
        c.addEventListener("click", () => editElement(L, null, x, y));
        grid.append(c);
      }
    }
    L.elements.forEach((e, i) => grid.append(makeTile(L, e, i, grid)));
  }
  grid.querySelectorAll(".tile").forEach(t => {
    const e = L.elements[+t.dataset.i]; if (!e) return;
    t.querySelector(".t").textContent = elementText(e);
    if (e.kind === "speed") t.querySelector("small").textContent = elementSub(e);
    const st = elementState(e);
    t.classList.toggle("active", st === "active");
    t.classList.toggle("on", st === "on");
    const x = e.kind === "executor" && execOf(e.ref), s = seqOf(x ? x.sequence : e.kind === "sequence" ? e.ref : "");
    if (s) paintSeq(t, s, e.color);
  });
}

function placeTile(t, e) {
  t.style.gridColumn = `${e.x + 1} / span ${e.w}`;
  t.style.gridRow = `${e.y + 1} / span ${e.h}`;
}

function makeTile(L, e, i, grid) {
  const t = el("div", "tile kind-" + e.kind);
  t.dataset.i = i;
  t.append(el("span", "t", elementText(e)));
  const sub = elementSub(e);
  if (sub) t.append(el("small", "", sub));
  paint(t, e.color);
  placeTile(t, e);
  if (editing) {
    const grip = el("div", "grip"); t.append(grip);
    dragTile(L, e, t, grid, grip);
  } else if (e.kind !== "label") {
    t.addEventListener("pointerdown", (ev) => { t.setPointerCapture(ev.pointerId); pressElement(e, true); });
    t.addEventListener("pointerup", () => pressElement(e, false));
    t.addEventListener("pointercancel", () => pressElement(e, false));
  }
  return t;
}

function dragTile(L, e, t, grid, grip) {
  // Verschieben oder (am Griff) Größe ändern, eingerastet im Raster. Ohne Bewegung: bearbeiten.
  t.addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    const resize = ev.target === grip;
    const rect = grid.getBoundingClientRect();
    const cw = rect.width / L.cols, ch = rect.height / L.rows;
    const start = { x: ev.clientX, y: ev.clientY, ex: e.x, ey: e.y, ew: e.w, eh: e.h };
    let moved = false;
    t.setPointerCapture(ev.pointerId);
    const move = (mv) => {
      const dx = Math.round((mv.clientX - start.x) / cw), dy = Math.round((mv.clientY - start.y) / ch);
      if (dx || dy) moved = true;
      if (resize) {
        e.w = Math.max(1, Math.min(L.cols - e.x, start.ew + dx));
        e.h = Math.max(1, Math.min(L.rows - e.y, start.eh + dy));
      } else {
        e.x = Math.max(0, Math.min(L.cols - e.w, start.ex + dx));
        e.y = Math.max(0, Math.min(L.rows - e.h, start.ey + dy));
      }
      placeTile(t, e);
    };
    const up = () => {
      t.removeEventListener("pointermove", move);
      t.removeEventListener("pointerup", up);
      if (moved) saveLayout(L); else editElement(L, e);
    };
    t.addEventListener("pointermove", move);
    t.addEventListener("pointerup", up);
  });
}

const saveLayout = (L) => api("PUT", "/api/layouts/" + L.number, L);

// ------------------------------------------------------------------ Dialoge
function openDialog(title, build, onSave, onDelete) {
  const d = $("dialog"); d.textContent = "";
  d.append(el("h3", "", title));
  const getters = build(d) || (() => ({}));
  const actions = el("div", "actions");
  if (onDelete) {
    const del = el("button", "danger left", "Löschen");
    del.addEventListener("click", async () => { await onDelete(); closeDialog(); });
    actions.append(del);
  }
  const cancel = el("button", "", "Abbrechen");
  cancel.addEventListener("click", closeDialog);
  const ok = el("button", "go", "Speichern");
  ok.addEventListener("click", async () => { if ((await onSave(getters())) !== false) closeDialog(); });
  actions.append(cancel, ok);
  d.append(actions);
  $("modal").classList.remove("hidden");
}
function closeDialog() { $("modal").classList.add("hidden"); }
$("modal").addEventListener("click", (ev) => { if (ev.target === $("modal")) closeDialog(); });

function field(parent, label, input) {
  const l = el("label", "", label); l.append(input); parent.append(l); return input;
}
function textInput(value, placeholder) {
  const i = el("input"); i.value = value === undefined || value === null ? "" : value; if (placeholder) i.placeholder = placeholder; return i;
}
function numInput(value, min, max) {
  const i = el("input"); i.type = "number"; i.value = value; i.min = min; if (max) i.max = max; return i;
}
function selectInput(options, value) {
  const s = el("select");
  options.forEach(([v, t]) => { const o = el("option", "", t); o.value = v; s.append(o); });
  s.value = value !== undefined && value !== null ? value : options[0] ? options[0][0] : "";
  return s;
}
function swatches(parent, value) {
  let cur = value || "";
  const box = el("div", "swatches");
  COLORS.forEach(c => {
    const b = el("button", c === cur ? "cur" : "", c ? "" : "–");
    b.type = "button"; b.title = c || "keine Farbe";
    if (c) b.style.background = c;
    b.addEventListener("click", () => { cur = c; box.querySelectorAll("button").forEach(x => x.classList.toggle("cur", x === b)); });
    box.append(b);
  });
  const l = el("label", "", "Farbe"); l.append(box); parent.append(l);
  return () => cur;
}

function refOptions(kind) {
  if (!state) return [];
  if (kind === "group") return state.groups.map(g => [String(g.number), `${g.number} ${g.label || ""}`]);
  if (kind === "preset") return state.presets.map(p => [`${p.type}.${p.number}`, `${p.type}.${p.number} ${p.label || p.type_name}`]);
  if (kind === "macro") return ui.macros.map(m => [String(m.number), `${m.number} ${m.label || ""}`]);
  if (kind === "sequence") return state.sequences.map(s => [String(s.number), `${s.number} ${s.label || ""}`]);
  if (kind === "speed") return state.speed_masters.map(m => [String(m.number), speedText(m)]);
  if (kind === "executor") return state.executors.map(x => [String(x.number), `${state.page}.${x.number} ${x.label || "(leer)"}`]);
  return null;
}

// Preset überschreiben: Auswahl für Quelle und Ziel. Das Ziel ist ein anderes Preset desselben Typs, auch ein neues.
function sourceOptions(cur) {
  const opts = refOptions("preset") || [];
  if (cur && !opts.some(o => o[0] === cur)) opts.push([cur, cur + " (gibt es nicht)"]);
  if (!cur) opts.unshift(["", opts.length ? "Bitte wählen" : "Noch kein Preset in der Show"]);
  return opts;
}
function targetOptions(source, cur) {
  const type = source.split(".")[0] + ".", same = (refOptions("preset") || []).filter(o => o[0].indexOf(type) === 0);
  const opts = same.filter(o => o[0] !== source), free = type + (Math.max(0, ...same.map(o => +o[0].split(".")[1])) + 1);
  if (cur && !opts.some(o => o[0] === cur)) opts.push([cur, cur + " (wird beim ersten Mal angelegt)"]);
  else if (source) opts.push([free, free + " neu anlegen"]);
  if (!cur) opts.unshift(["", "Bitte wählen"]);
  return opts;
}
const canOverwrite = (source, target) => !target || (source !== target && source.split(".")[0] === target.split(".")[0]);
const OVERWRITE_HELP = "Schreibt den Inhalt des ersten Presets in das zweite, ohne Umweg über den Programmer. Am Licht ändern sich nur Cues, die dem überschriebenen Preset folgen. Auswahl und Programmer sind danach leer (ClearAll).";

function editElement(L, e, x, y) {
  const isNew = !e;
  const cur = e || { kind: "group", ref: "", x, y, w: 2, h: 2, label: "", color: "" };
  openDialog(isNew ? "Element hinzufügen" : "Element bearbeiten", (d) => {
    const kind = field(d, "Typ", selectInput(Object.entries(KIND_NAMES), cur.kind));
    const refBox = el("div"); d.append(refBox);
    let refGet = () => cur.ref;
    const buildRef = () => {
      refBox.textContent = "";
      const opts = refOptions(kind.value);
      if (opts) {
        if (!opts.length) { refBox.append(el("p", "hint", "Im Pool gibt es dafür noch nichts.")); refGet = () => ""; return; }
        const s = field(refBox, "Objekt", selectInput(opts, opts.some(o => o[0] === cur.ref) ? cur.ref : kind.value === "speed" ? mainSpeed() : opts[0][0]));
        refGet = () => s.value;
      } else if (kind.value === "command") {
        const i = field(refBox, "Befehl", textInput(cur.ref, "z. B. Fixture 1 Thru 8 At Full"));
        refGet = () => i.value.trim();
      } else refGet = () => "";
    };
    kind.addEventListener("change", buildRef); buildRef();
    const label = field(d, "Beschriftung (leer = automatisch)", textInput(cur.label));
    const two = el("div", "two"); d.append(two);
    const w = field(two, "Breite", numInput(cur.w, 1, L.cols));
    const h = field(two, "Höhe", numInput(cur.h, 1, L.rows));
    const color = swatches(d, cur.color);
    return () => ({ kind: kind.value, ref: refGet(), label: label.value.trim(), w: +w.value || 1, h: +h.value || 1, color: color() });
  }, async (v) => {
    if (v.kind !== "label" && !v.ref) { logLine({ cmd: "Layout", ok: false, msg: "Bitte ein Objekt oder einen Befehl wählen" }); return false; }
    if (v.kind === "label" && !v.label) { logLine({ cmd: "Layout", ok: false, msg: "Beschriftung fehlt" }); return false; }
    Object.assign(cur, v);
    cur.w = Math.min(cur.w, L.cols - cur.x); cur.h = Math.min(cur.h, L.rows - cur.y);   // im Raster bleiben
    if (isNew) L.elements.push(cur);
    await saveLayout(L);
  }, isNew ? null : async () => { L.elements.splice(L.elements.indexOf(e), 1); await saveLayout(L); });
}

function editLayoutSettings(L) {
  openDialog(`Layout ${L.number}`, (d) => {
    const label = field(d, "Name", textInput(L.label));
    const two = el("div", "two"); d.append(two);
    const cols = field(two, "Spalten", numInput(L.cols, 4, 64));
    const rows = field(two, "Zeilen", numInput(L.rows, 2, 48));
    return () => ({ label: label.value.trim(), cols: +cols.value, rows: +rows.value });
  }, async (v) => { Object.assign(L, v); await saveLayout(L); },
  async () => { await api("DELETE", "/api/layouts/" + L.number); });
}

function editView(v) {
  const isNew = !v;
  const number = v ? v.number : Math.max(0, ...ui.views.map(x => x.number)) + 1;
  openDialog(isNew ? "Neue View" : `View ${number}`, (d) => {
    const label = field(d, "Name", textInput(v ? v.label : ""));
    const opts = [["fixtures", "Fixtures"], ["macros", "Makro-Pool"],
                  ...ui.layouts.map(l => [`layout:${l.number}`, `Layout ${l.number} ${l.label || ""}`]),
                  ["new", "Neues Layout …"]];
    const main = field(d, "Inhalt", selectInput(opts, v ? v.main : "new"));
    return () => ({ label: label.value.trim(), main: main.value });
  }, async (val) => {
    if (val.main === "new") {
      const ln = Math.max(0, ...ui.layouts.map(l => l.number)) + 1;
      await api("PUT", "/api/layouts/" + ln, { label: val.label || `Layout ${ln}`, cols: 24, rows: 14, elements: [] });
      val.main = `layout:${ln}`;
    }
    await api("PUT", "/api/views/" + number, { label: val.label || `View ${number}`, main: val.main });
    currentView = number; localStorage.setItem("kl.view", number);
  }, isNew ? null : async () => { await api("DELETE", "/api/views/" + number); });
}

function editMacro(n) {
  const m = macroOf(n);
  openDialog(`Makro ${n}`, (d) => {
    const label = field(d, "Name", textInput(m ? m.label : ""));
    const lines = field(d, "Befehle (eine Zeile je Befehl)", el("textarea"));
    lines.value = m ? m.lines.join("\n") : "";
    lines.placeholder = "ClearAll\nGroup 1 At Full\nGo Executor 201";
    const color = swatches(d, m && m.color);
    return () => ({ label: label.value.trim(), lines: lines.value, color: color() });
  }, async (v) => { await api("PUT", "/api/macros/" + n, v); },
  m ? async () => { await api("DELETE", "/api/macros/" + n); } : null);
}

// Prioritäten wie in grandMA3, die stärkste zuerst
const PRIORITIES = [["Super", "Super: über allem, auch über dem Programmer"], ["Swap", "Swap: Dimmer über allen anderen"],
  ["HTP", "HTP: der hellste Dimmer gewinnt"], ["Highest", "Highest"], ["High", "High"],
  ["LTP", "LTP: die zuletzt gestartete gewinnt"], ["Low", "Low"], ["Lowest", "Lowest"]];
const PRIORITY_HINT = "Die Sequenz mit der höheren Priorität liegt oben. Geht sie aus, ist das Licht darunter wieder da.";

function editExecButtons(x) {
  const seq = seqOf(x.sequence);
  openDialog(`Executor ${state.page}.${x.number}`, (d) => {
    const opts = ui.exec_functions.map(f => [f, FN_NAMES[f] || f]);
    const b1 = field(d, "Obere Taste", selectInput(opts, x.buttons ? x.buttons[0] : "go"));
    const b2 = field(d, "Untere Taste", selectInput(opts, x.buttons ? x.buttons[1] : "off"));
    d.append(el("p", "hint", "Temp: an solange gedrückt · Flash: voll an solange gedrückt · Swap: wie Flash, alle anderen Sequenzen dunkel"));
    const prio = field(d, "Priorität der Sequenz", selectInput(PRIORITIES, seq ? seq.priority : "LTP"));
    d.append(el("p", "hint", PRIORITY_HINT));
    return () => ({ functions: [b1.value, b2.value], priority: prio.value });
  }, async (v) => {
    await api("PUT", `/api/executors/${x.number}/buttons`, { functions: v.functions });
    if (seq && v.priority !== seq.priority) run(`Set Sequence ${seq.number} Priority "${v.priority}"`);
  });
}

// ------------------------------------------------------------------ Executor-Leiste
function renderExecutors() {
  const bar = $("execs");
  $("pageno").textContent = state.page;
  if (!bar.children.length) {
    state.executors.forEach(ex => {
      const e = el("div", "ex"); e.dataset.ex = ex.number;
      e.innerHTML = '<button class="cfg">⚙</button><div class="no"></div><div class="lbl"></div><div class="cue"></div><input type="range" min="0" max="100"><button class="b1"></button><button class="b2"></button>';
      const f = e.querySelector("input");
      f.addEventListener("input", () => send({ executor: { number: ex.number, value: +f.value } }));
      [1, 2].forEach(b => {
        const btn = e.querySelector(".b" + b);
        btn.addEventListener("pointerdown", (ev) => { btn.setPointerCapture(ev.pointerId); send({ exec_button: { number: ex.number, button: b, down: true } }); });
        btn.addEventListener("pointerup", () => send({ exec_button: { number: ex.number, button: b, down: false } }));
      });
      e.querySelector(".cfg").addEventListener("click", () => {
        const x = execOf(ex.number);
        if (x && x.sequence !== null) editExecButtons(x);
        else logLine({ cmd: "Executor " + ex.number, ok: false, msg: "Erst eine Sequenz zuweisen (Assign Sequence n Executor " + ex.number + ")" });
      });
      bar.append(e);
    });
  }
  state.executors.forEach(ex => {
    const e = bar.querySelector(`[data-ex="${ex.number}"]`); if (!e) return;
    const used = ex.sequence !== null;
    e.classList.toggle("empty", !used);
    e.classList.toggle("on", used && ex.current !== null);
    e.classList.toggle("flash", !!ex.flash);
    paintSeq(e, seqOf(ex.sequence));
    e.querySelector(".no").textContent = state.page + "." + ex.number;
    e.querySelector(".lbl").textContent = used ? ex.label : "";
    e.querySelector(".lbl").title = used ? ex.label : "";
    e.querySelector(".cue").textContent = used ? (ex.current === null ? "aus" : "Cue " + ex.current + (ex.cue_label ? " " + ex.cue_label : "")) : "";
    const f = e.querySelector("input"); f.disabled = !used;
    if (document.activeElement !== f) f.value = used ? ex.master : 0;
    const fns = ex.buttons || ["go", "off"];
    e.querySelector(".b1").textContent = FN_NAMES[fns[0]];
    e.querySelector(".b2").textContent = FN_NAMES[fns[1]];
    e.querySelectorAll(".b1, .b2").forEach(b => b.disabled = !used);
  });
}


// ------------------------------------------------------------------ Merkmale (wie Preset-Typen)
const FEATURES = { 1: "Dimmer", 2: "Position", 3: "Gobo", 4: "Color", 5: "Beam", 6: "Focus", 7: "Control", 8: "Shapers", 9: "Video" };
function featureOf(attr) {   // gleiche Zuordnung wie engine.feature_of
  const a = attr.split("@")[0].split("#")[0].toLowerCase();
  const st = (...p) => p.some(x => a.startsWith(x));
  if (st("dimmer")) return 1;
  if (st("pan", "tilt", "xyz", "position")) return 2;
  if (st("gobo", "anim")) return 3;
  if (st("color", "cto", "ctc", "ctb", "tint", "hue", "saturation")) return 4;
  if (st("shutter", "strobe", "iris", "prism", "effects", "beam", "frost")) return 5;
  if (st("zoom", "focus")) return 6;
  if (st("blade", "shaper")) return 8;
  if (st("video", "media")) return 9;
  return 7;
}
const shortAttr = (a) => a.replace(/^ColorAdd_/, "").replace(/^ColorRGB_/, "").replace(/^ColorSub_/, "Sub ");

// ------------------------------------------------------------------ Encoder-Leiste
let encFeature = +(localStorage.getItem("kl.feature") || 1);
const encPending = new Map();   // Attribut -> aufgelaufene Änderung, wird gebündelt gesendet
setInterval(() => {
  encPending.forEach((d, attr) => send({ encoder: { attribute: attr, delta: d } }));
  encPending.clear();
}, 60);

function knobStyle(k, v) { k.style.setProperty("--v", Math.max(0, Math.min(100, v))); }

function renderEncoders() {
  const attrs = state.attributes || [];
  const tabs = $("feattabs");
  if (!tabs.children.length) {
    Object.entries(FEATURES).forEach(([n, name]) => {
      const t = el("button", "ftab"); t.dataset.f = n;
      t.append(el("span", "fno", n), el("span", "fname", name));
      t.addEventListener("click", () => { encFeature = +n; localStorage.setItem("kl.feature", n); renderEncoders(); });
      tabs.append(t);
    });
  }
  tabs.querySelectorAll(".ftab").forEach(t => {
    const f = +t.dataset.f, mine = attrs.filter(a => a.feature === f);
    t.classList.toggle("cur", f === encFeature);
    t.classList.toggle("has", mine.length > 0);
    t.classList.toggle("prog", mine.some(a => a.programmed));
  });
  const box = $("encoders");
  const mine = attrs.filter(a => a.feature === encFeature);
  const key = encFeature + ":" + mine.map(a => a.attribute).join(",");
  if (box.dataset.key !== key) {
    box.dataset.key = key; box.textContent = "";
    if (!mine.length) box.append(el("div", "hint", state.selection.length ? "Die Auswahl hat keine " + FEATURES[encFeature] + "-Attribute." : "Keine Auswahl – Fixtures oder eine Gruppe wählen."));
    mine.forEach(a => box.append(makeEncoder(a.attribute)));
  }
  mine.forEach(a => {
    const e = box.querySelector(`[data-attr="${CSS.escape(a.attribute)}"]`); if (!e) return;
    e.classList.toggle("prog", a.programmed);
    if (!e.classList.contains("drag")) {
      e.querySelector(".ev").textContent = Math.round(a.value);
      knobStyle(e.querySelector(".knob"), a.value);
    }
  });
}

function makeEncoder(attr) {
  const e = el("div", "enc"); e.dataset.attr = attr;
  const k = el("div", "knob"); k.append(el("i"));
  e.append(el("span", "en", shortAttr(attr)), k, el("span", "ev", "0"));
  e.title = attr + " – ziehen, Mausrad oder Doppelklick für einen Wert";
  const bump = (d) => {
    encPending.set(attr, (encPending.get(attr) || 0) + d);
    const ev = e.querySelector(".ev"), v = Math.max(0, Math.min(100, (+ev.textContent || 0) + d));
    ev.textContent = Math.round(v); knobStyle(k, v);
  };
  e.addEventListener("wheel", (ev) => { ev.preventDefault(); bump((ev.deltaY < 0 ? 1 : -1) * (ev.shiftKey ? 10 : 1)); }, { passive: false });
  e.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    e.setPointerCapture(ev.pointerId); e.classList.add("drag");
    let last = ev.clientY, lastX = ev.clientX;
    const move = (mv) => {
      const d = ((last - mv.clientY) + (mv.clientX - lastX)) / 2;   // hoch oder rechts = mehr
      if (Math.abs(d) >= 1) { bump(Math.round(d)); last = mv.clientY; lastX = mv.clientX; }
    };
    const up = () => { e.classList.remove("drag"); e.removeEventListener("pointermove", move); e.removeEventListener("pointerup", up); };
    e.addEventListener("pointermove", move); e.addEventListener("pointerup", up);
  });
  e.addEventListener("dblclick", () => {
    openDialog(attr, (d) => {
      const v = field(d, "Wert in % (0–100)", numInput(+e.querySelector(".ev").textContent, 0, 100));
      setTimeout(() => v.select(), 0);
      return () => ({ value: +v.value });
    }, (r) => { send({ encoder: { attribute: attr, value: r.value } }); });
  });
  return e;
}

// ------------------------------------------------------------------ Pool-Fenster
function presetSwatch(p) {
  const v = p.preview || {};
  if (p.type === 4) {
    const c = el("i", "swatch");
    c.style.background = lampColor(Object.assign({}, v, { Dimmer: 100 }));
    return c;
  }
  if (p.type === 1 && "Dimmer" in v) {
    const c = el("i", "swatch dim", String(Math.round(v.Dimmer)));
    c.style.background = `rgb(${v.Dimmer * 2.55 | 0},${v.Dimmer * 2.55 | 0},${v.Dimmer * 2.55 | 0})`;
    c.style.color = v.Dimmer > 55 ? "#000" : "#fff";
    return c;
  }
  return null;
}
function poolRow(title, cls, tiles) {
  const row = el("div", "poolrow");
  row.append(el("div", "poolhead " + cls, title));
  const box = el("div", "pooltiles"); tiles.forEach(t => box.append(t)); row.append(box);
  return row;
}
function renderPoolsView() {
  const view = $("view");
  const key = JSON.stringify([state.groups, state.presets, ui.macros, state.sequences.map(s => [s.number, s.label, s.current, s.priority, seqColor(s), cueStripes(s)]), state.selection, editing]);
  if (view.dataset.key === key && view.querySelector(".pools")) return;
  view.dataset.key = key; view.textContent = "";
  const wrap = el("div", "pools");
  const slots = (items, min) => Math.max(min, ...items.map(x => x.number));
  // Gruppen
  const gt = [];
  for (let n = 1; n <= slots(state.groups, 12); n++) {
    const g = state.groups.find(x => x.number === n);
    gt.push(g ? poolTile(n, g.label || "Gruppe " + n, { sub: groupSub(g),
      cls: state.selection.length && sameSet(g.fixtures, state.selection) ? "cur" : "", onClick: () => run("Group " + n) })
      : poolTile(n, "", { cls: "free" }));
  }
  wrap.append(poolRow("Gruppen", "h-group", gt));
  // Presets je Typ (Dimmer und Color immer, die anderen wenn belegt)
  Object.entries(FEATURES).forEach(([t, name]) => {
    t = +t;
    const ps = state.presets.filter(p => p.type === t);
    if (!ps.length && t !== 1 && t !== 4) return;
    const tiles = [];
    for (let n = 1; n <= slots(ps, 12); n++) {
      const p = ps.find(x => x.number === n);
      if (!p) { tiles.push(poolTile(t + "." + n, "", { cls: "free" })); continue; }
      const tile = poolTile(t + "." + n, p.label || name + " " + n, { onClick: () => run("At Preset " + t + "." + n) });
      const sw = presetSwatch(p);
      if (sw) { tile.classList.add("withsw"); tile.insertBefore(sw, tile.querySelector(".pname")); }
      tiles.push(tile);
    }
    wrap.append(poolRow(t + " " + name, "h-preset", tiles));
  });
  // Sequenzen
  const st = state.sequences.map(s => poolTile(s.number, s.label || "Seq " + s.number,
    { sub: (s.current === null ? "aus" : "Cue " + s.current) + (s.priority === "LTP" ? "" : " · " + s.priority),
      cls: s.current !== null ? "running" : "", seq: s,
      onClick: () => editing ? openSequence(s.number) : run("Go Sequence " + s.number) }));
  wrap.append(poolRow("Sequenzen", "h-seq", st.length ? st : [poolTile("", "leer", { cls: "free" })]));
  // Makros
  const mt = [];
  for (let n = 1; n <= slots(ui.macros, 12); n++) {
    const m = macroOf(n);
    mt.push(m ? poolTile(n, m.label || "Makro " + n, { color: m.color, onClick: () => editing ? editMacro(n) : run("Macro " + n) })
      : poolTile(n, editing ? "+" : "", { cls: "free", onClick: () => editing && editMacro(n) }));
  }
  wrap.append(poolRow("Makros", "h-macro", mt));
  view.append(wrap);
}

// ------------------------------------------------------------------ Playbacks
function renderPlaybacks() {
  const view = $("view");
  let box = view.querySelector(".playbacks");
  if (!box) {
    view.textContent = "";
    box = el("div", "playbacks");
    state.executors.forEach(ex => {
      const c = el("div", "pb"); c.dataset.ex = ex.number;
      c.innerHTML = '<div class="pbhead"><span class="no"></span><b class="lbl"></b><span class="cue"></span></div>' +
        '<button class="b2"></button><div class="pbval"></div>' +
        '<div class="pbfader"><input type="range" min="0" max="100"></div><button class="b1"></button>';
      const f = c.querySelector("input");
      f.addEventListener("input", () => { send({ executor: { number: ex.number, value: +f.value } }); c.querySelector(".pbval").textContent = f.value + " %"; });
      [1, 2].forEach(b => {
        const btn = c.querySelector(".b" + b);
        btn.addEventListener("pointerdown", (ev) => { btn.setPointerCapture(ev.pointerId); send({ exec_button: { number: ex.number, button: b, down: true } }); });
        btn.addEventListener("pointerup", () => send({ exec_button: { number: ex.number, button: b, down: false } }));
      });
      box.append(c);
    });
    view.append(box);
  }
  state.executors.forEach(ex => {
    const c = box.querySelector(`[data-ex="${ex.number}"]`); if (!c) return;
    const used = ex.sequence !== null;
    c.classList.toggle("empty", !used);
    c.classList.toggle("on", used && ex.current !== null);
    c.classList.toggle("flash", !!ex.flash);
    paintSeq(c, seqOf(ex.sequence));
    c.querySelector(".no").textContent = state.page + "." + ex.number;
    c.querySelector(".lbl").textContent = used ? ex.label : "";
    c.querySelector(".cue").textContent = used ? (ex.current === null ? "aus" : "Cue " + ex.current + (ex.cue_label ? " " + ex.cue_label : "")) : "";
    const f = c.querySelector("input"); f.disabled = !used;
    if (document.activeElement !== f) { f.value = used ? ex.master : 0; c.querySelector(".pbval").textContent = used ? Math.round(ex.master) + " %" : ""; }
    const fns = ex.buttons || ["go", "off"];
    c.querySelector(".b1").textContent = used ? FN_NAMES[fns[0]] : "";
    c.querySelector(".b2").textContent = used ? FN_NAMES[fns[1]] : "";
    c.querySelectorAll(".b1, .b2").forEach(b => b.disabled = !used);
  });
}

// ------------------------------------------------------------------ Fixture Sheet
function renderSheet() {
  const view = $("view");
  const fx = state.fixtures;
  if (!fx.length) { view.textContent = ""; view.append(el("p", "hint", "Noch keine Fixtures gepatcht.")); return; }
  // Spalten: alle Attribute, nach Merkmal sortiert
  const attrs = [...new Set(fx.flatMap(f => Object.keys(f.values)))];
  attrs.sort((a, b) => featureOf(a) - featureOf(b) || attrs.indexOf(a) - attrs.indexOf(b));
  const key = attrs.join(",") + "|" + fx.map(f => f.fid).join(",");
  let table = view.querySelector("table.sheet");
  if (!table || view.dataset.key !== key) {
    view.dataset.key = key; view.textContent = "";
    table = el("table", "sheet");
    const h1 = el("tr"), h2 = el("tr");
    ["", "Name", "FID", "Patch"].forEach((t, i) => { const th = el("th", i ? "fixed" : "fixed sw", t); th.rowSpan = 2; h1.append(th); });
    let lastF = null;
    attrs.forEach(a => {
      const f = featureOf(a);
      if (f !== lastF) { const th = el("th", "feat", FEATURES[f]); th.colSpan = attrs.filter(x => featureOf(x) === f).length; h1.append(th); lastF = f; }
      h2.append(el("th", "attr", shortAttr(a)));
    });
    const thead = el("thead"); thead.append(h1, h2); table.append(thead);
    const tb = el("tbody");
    fx.forEach(f => {
      const tr = el("tr"); tr.dataset.fid = f.fid;
      tr.append(el("td", "sw"), el("td", "name"), el("td", "fid", f.fid), el("td", "addr", f.address));
      attrs.forEach(a => { const td = el("td", "v"); td.dataset.a = a; tr.append(td); });
      tr.addEventListener("click", (ev) => onTile(f.fid, ev));
      tb.append(tr);
    });
    table.append(tb); view.append(table);
  }
  fx.forEach(f => {
    const tr = table.querySelector(`tr[data-fid="${f.fid}"]`); if (!tr) return;
    tr.classList.toggle("sel", f.selected);
    tr.querySelector(".sw").style.background = lampColor(f.values);
    tr.querySelector(".name").textContent = f.type + " " + f.fid;
    tr.querySelectorAll("td.v").forEach(td => {
      const a = td.dataset.a;
      td.textContent = a in f.values ? Math.round(f.values[a]) : "";
      td.classList.toggle("prog", a in f.programmer);
    });
  });
}

// ------------------------------------------------------------------ Selection Grid
function renderSelGrid() {
  const view = $("view");
  const grid = state.selection_grid || [];
  const m = state.matricks_values || {};
  const key = JSON.stringify([grid, m]);
  if (view.dataset.key === key && view.querySelector(".selgrid")) return;
  view.dataset.key = key; view.textContent = "";
  const wrap = el("div", "selgridwrap");
  const tools = el("div", "gridtools");
  const step = (name, op, v) => {
    const b = el("div", "gtool");
    const minus = el("button", "", "−"), plus = el("button", "", "+");
    minus.addEventListener("click", () => run(`MAtricks${op} ${Math.max(0, v - 1)}`));
    plus.addEventListener("click", () => run(`MAtricks${op} ${v + 1 < 2 ? 2 : v + 1}`));
    b.append(el("small", "", name), minus, el("b", "", v || "–"), plus);
    return b;
  };
  tools.append(step("Block", "Block", m.block || 0), step("Group", "Group", m.group || 0), step("Wings", "Wings", m.wings || 0));
  const sh = el("button", m.shuffle ? "on" : "", "Shuffle"); sh.addEventListener("click", () => run("MAtricksShuffle"));
  const rs = el("button", "", "Reset"); rs.addEventListener("click", () => run("MAtricksReset"));
  tools.append(sh, rs, el("span", "hint", grid.length + " Fixtures ausgewählt · " + (state.matricks || "aus")));
  wrap.append(tools);
  const cols = Math.max(12, ...grid.map(g => g.x + 2)), rows = Math.max(6, ...grid.map(g => g.y + 2));
  const g = el("div", "selgrid");
  g.style.gridTemplateColumns = `28px repeat(${cols}, 48px)`;
  g.style.gridTemplateRows = `22px repeat(${rows}, 48px)`;
  const put = (node, col, row) => { node.style.gridColumn = col; node.style.gridRow = row; g.append(node); };
  for (let x = 0; x < cols; x++) put(el("div", "ax", x), x + 2, 1);
  for (let y = 0; y < rows; y++) {
    put(el("div", "ax", y), 1, y + 2);
    for (let x = 0; x < cols; x++) put(el("div", "gcell"), x + 2, y + 2);
  }
  grid.forEach(c => {
    const t = el("div", "gfx", c.fid);
    t.style.gridColumn = c.x + 2; t.style.gridRow = c.y + 2;
    t.title = "Fixture " + c.fid + " – klicken zum Abwählen";
    t.addEventListener("click", () => {
      const ids = state.selection.filter(f => f !== c.fid);
      run(ids.length ? "Fixture " + ids.join(" + ") : "Clear");
    });
    g.append(t);
  });
  if (!grid.length) wrap.append(el("p", "hint", "Keine Auswahl. Fixtures oder eine Gruppe wählen, dann zeigt das Raster ihre Reihenfolge und Verteilung."));
  wrap.append(g);
  view.append(wrap);
}

// ------------------------------------------------------------------ Seitenleiste
let poolsKey = "";
function renderPools() {
  const key = JSON.stringify([state.groups, state.presets.map(x => [x.type, x.number, x.label]), state.selection]);
  if (key === poolsKey) return;       // bei hunderten Kacheln zu teuer für zehnmal je Sekunde
  poolsKey = key;
  const g = $("groups"); g.textContent = "";
  state.groups.forEach(x => g.append(poolTile(x.number, x.label || ("Gruppe " + x.number),
    { sub: groupSub(x), cls: state.selection.length && sameSet(x.fixtures, state.selection) ? "cur" : "",
      onClick: () => run("Group " + x.number) })));
  if (!state.groups.length) g.append(el("div", "empty", 'Store Group 1 Label "Name"'));
  const p = $("presets"); p.textContent = "";
  state.presets.forEach(x => p.append(poolTile(x.type + "." + x.number, x.label || (x.type_name + " " + x.number),
    { sub: x.type_name, onClick: () => run("At Preset " + x.type + "." + x.number) })));
  if (!state.presets.length) p.append(el("div", "empty", "Store Preset 4.1"));
}
function renderSequence() {
  const seq = state.sequences.find(s => s.number === state.selected_sequence);
  $("seqtitle").textContent = "Sequenz " + state.selected_sequence + (seq && seq.label ? " · " + seq.label : "");
  const cues = $("cues"); cues.textContent = "";
  (seq ? seq.cues : []).forEach(c => {
    const d = el("div", seq.current === c.number ? "cur" : "");
    paint(d, c.color);
    d.append(el("span", "n", c.number), el("span", "chip", (c.label || "") + (c.fade ? `  (${c.fade}s)` : "")));
    d.addEventListener("click", () => run("Goto Sequence " + seq.number + " Cue " + c.number));
    cues.append(d);
  });
}
function renderState() {
  const info = [];
  if (state.selection.length) info.push("Auswahl: " + state.selection.join(", "));
  if (state.matricks && state.matricks !== "aus") info.push("Verteilung: " + state.matricks);
  if (state.phasers) info.push(state.phasers + " Phaser im Programmer");
  $("selinfo").textContent = info.join("  ·  ");
  renderPools(); renderSequence(); renderExecutors(); renderEncoders(); renderMain(false);
  if (window.renderRunning) renderRunning();
  renderSpeed();
  if (document.activeElement !== $("gm")) { $("gm").value = state.grandmaster; $("gmv").textContent = Math.round(state.grandmaster); }
}

let speedOptions = "", speedDrag = false;
function renderSpeed() {
  const opts = refOptions("speed"), key = JSON.stringify(opts), sel = $("spd");
  if (key !== speedOptions) {
    sel.textContent = ""; sel.append(...selectInput(opts).children); speedOptions = key;
  }
  if (document.activeElement !== sel) {
    const cur = localStorage.getItem("kl.speed");        // nur gesetzt, wenn jemand selbst gewählt hat
    sel.value = opts.some(o => o[0] === cur) ? cur : mainSpeed();
  }
  const m = speedOf(sel.value);
  if (m && document.activeElement !== $("spdbpm") && !speedDrag) $("spdbpm").value = m.bpm;
  if (m && !speedDrag) $("spdfader").value = m.bpm;
}

// ------------------------------------------------------------------ Bedienung
$("editbtn").addEventListener("click", () => {
  editing = !editing;
  document.body.classList.toggle("editing", editing);
  renderViews(); renderMain(true);
});

const cmd = $("cmd");
cmd.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") {
    const line = cmd.value.trim(); if (!line) return;
    run(line); hist.push(line); histPos = hist.length; cmd.value = "";
  } else if (ev.key === "ArrowUp") { if (histPos > 0) cmd.value = hist[--histPos]; ev.preventDefault(); }
  else if (ev.key === "ArrowDown") { histPos = Math.min(hist.length, histPos + 1); cmd.value = hist[histPos] || ""; ev.preventDefault(); }
  else if (ev.key === "Escape") cmd.value = "";
});
["Fixture", "Group", "Executor", "Macro", "Thru", "+", "-", "At", "Full", "Preset", "Store", "Cue", "Sequence", "Phaser", "Clear", "Enter"].forEach(k => {
  const b = el("button", "", k);
  b.addEventListener("click", () => {
    if (k === "Enter") cmd.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    else if (k === "Clear" && !cmd.value.trim()) run("Clear");
    else cmd.value = (cmd.value.trimEnd() + " " + k + " ").trimStart();
    cmd.focus();
  });
  $("keys").append(b);
});
$("go").addEventListener("click", () => run("Go Sequence " + (state ? state.selected_sequence : 1)));
$("goback").addEventListener("click", () => run("GoBack Sequence " + (state ? state.selected_sequence : 1)));
$("off").addEventListener("click", () => run("Off Sequence " + (state ? state.selected_sequence : 1)));
$("pgup").addEventListener("click", () => run("Page +"));
$("pgdn").addEventListener("click", () => run("Page -"));
$("spd").addEventListener("change", () => { localStorage.setItem("kl.speed", $("spd").value); renderSpeed(); });
$("spdbpm").addEventListener("change", (ev) => { if (ev.target.value !== "") run(`SpeedMaster ${$("spd").value} At ${Math.max(0, +ev.target.value)}`); });
$("spdbpm").addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.target.blur(); });
// Beim Ziehen wirkt das Tempo sofort, der Befehl beim Loslassen speichert es
$("spdfader").addEventListener("input", (ev) => { speedDrag = true; $("spdbpm").value = ev.target.value; send({ speed: { number: +$("spd").value, bpm: +ev.target.value } }); });
$("spdfader").addEventListener("change", (ev) => { speedDrag = false; run(`SpeedMaster ${$("spd").value} At ${ev.target.value}`); });
$("spdtap").addEventListener("pointerdown", () => { $("spdbpm").blur(); tapSpeed(+$("spd").value); });
$("spdtap").addEventListener("click", (ev) => { if (ev.detail === 0) tapSpeed(+$("spd").value); });   // Tastatur
$("gm").addEventListener("input", (ev) => { $("gmv").textContent = ev.target.value; send({ grandmaster: +ev.target.value }); });

async function loadLib() {
  const j = await (await fetch("/api/library")).json();
  $("libinfo").textContent = j.types.map(t => t.name).join(" · ");
}
async function importFile(url, file, label) {
  const fd = new FormData(); fd.append("file", file);
  const j = await (await fetch(url, { method: "POST", body: fd })).json();
  if (!j.ok) logLine({ cmd: label, ok: false, msg: j.msg });
  (j.warnings || []).forEach(w => logLine({ cmd: label, ok: false, msg: "Hinweis: " + w }));
  loadLib();
}
$("gdtf").addEventListener("change", async (ev) => {
  const fd = new FormData(); [...ev.target.files].forEach(f => fd.append("file", f));
  const j = await (await fetch("/api/library", { method: "POST", body: fd })).json();
  logLine({ cmd: "GDTF-Import", ok: !Object.keys(j.failed).length,
            msg: (j.added.length ? "geladen: " + j.added.join(", ") : "") + (Object.keys(j.failed).length ? " Fehler: " + JSON.stringify(j.failed) : "") });
  ev.target.value = ""; loadLib();
});
$("mvr").addEventListener("change", async (ev) => {
  const f = ev.target.files[0]; if (!f) return;
  if (confirm("Der bestehende Patch wird ersetzt. Fortfahren?")) await importFile("/api/import/mvr", f, "MVR-Import");
  ev.target.value = "";
});
$("ma3").addEventListener("change", async (ev) => {
  const f = ev.target.files[0]; if (!f) return;
  await importFile("/api/import/ma3", f, "MA3-Import"); ev.target.value = "";
});

connect(); loadLib(); cmd.focus();
