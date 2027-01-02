"use strict";
// Designer für die Bedienseite: Buttons, Fader, Farbfelder und Texte frei platzieren. Jede Änderung wird sofort gespeichert.

(() => {
  const page = $("designer");
  const GRID = 20;
  const FORMATS = [["1600x900", "Quer 16:9 (PC, Fernseher)"], ["1600x1200", "Quer 4:3 (Tablet)"],
                   ["900x1600", "Hoch 9:16 (Handy)"], ["1200x1600", "Hoch 3:4 (Tablet)"]];
  const NAMES = { button: "Button", fader: "Fader", text: "Text", color: "Farbfeld", select: "Dropdown", line: "Linie", rect: "Rechteck" };
  const isShape = (e) => e.kind === "line" || e.kind === "rect";
  const ACTIONS = { button: [["sequence", "Sequenz"], ["macro", "Makro"], ["command", "Befehl"], ["alloff", "Alle Sequenzen aus"], ["speed", "Tempo eintippen (BPM)"], ["preset", "Preset überschreiben"]],
                    fader: [["sequence", "Helligkeit einer Sequenz"], ["group", "Groupmaster einer Gruppe"],
                            ["grandmaster", "Gesamthelligkeit (Grand Master)"], ["speed", "Tempo (Speed Master)"]] };
  const EXTRAS = [["off", "Aus"], ["on", "An"], ["go", "Go+"], ["toggle", "Toggle"], ["goto", "Goto Cue"]];
  const FN_HELP = { toggle: "Tippen schaltet an, noch einmal tippen aus.", go: "Jedes Tippen geht zur nächsten Cue.",
    goback: "Tippen geht zur vorigen Cue.", off: "Tippen schaltet die Sequenz aus.", top: "Tippen startet bei Cue 1.",
    temp: "An, solange die Taste gehalten wird.", flash: "Sofort voll, solange die Taste gehalten wird.",
    swap: "Wie Flash, alles andere wird dunkel.", goto: "Jedes Tippen startet diese Cue." };

  let panel = null, defaultHelp = "", sheetId = 1, selected = null, snap = true, drag = false;
  let undo = [], redo = [], lastKey = "", lastTime = 0;
  let dirty = false, saving = false, timer = null;
  let stage, area, tabs, props, msg, undoBtn, redoBtn, qrBtn, scale = 1, addresses = [];

  const isOpen = () => !page.classList.contains("hidden");
  const sheet = () => panel.pages.find(s => s.id === sheetId) || panel.pages[0];     // bearbeitete Seite
  const sheetName = (s) => s.name || "Seite " + (panel.pages.indexOf(s) + 1);
  const allElements = () => [].concat(...panel.pages.map(s => s.elements));
  const current = () => sheet().elements.find(e => e.id === selected);
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const round = (v) => snap ? Math.round(v / GRID) * GRID : Math.round(v);
  function say(text, cls) { if (msg) { msg.textContent = text; msg.className = "smsg dmsg " + (cls || ""); } }

  // ---------------------------------------------------------------- Ändern, Rückgängig, Speichern
  function remember(before, key) {            // schnelles Tippen im selben Feld ist ein Schritt
    const now = Date.now();
    if (!key || key !== lastKey || now - lastTime > 1000) { undo.push(before); if (undo.length > 100) undo.shift(); }
    lastKey = key || ""; lastTime = now; redo = [];
  }
  function change(fn, key) {
    const before = JSON.stringify(panel);
    fn();
    if (JSON.stringify(panel) === before) return;
    remember(before, key); draw(); save();
  }
  function step(from, to) {
    if (!from.length) return;
    to.push(JSON.stringify(panel)); panel = JSON.parse(from.pop()); lastKey = "";
    if (!current()) selected = null;
    draw(); form(); save();
  }
  function save() { dirty = true; clearTimeout(timer); timer = setTimeout(flush, 250); }
  async function flush() {
    if (saving) return;                       // die laufende Runde nimmt die Änderung mit
    saving = true;
    while (dirty) {
      dirty = false;
      try {
        const j = await api("PUT", "/api/panel", panel);
        if (!j.ok) say(j.msg || "Speichern fehlgeschlagen", "err"); else if (!dirty) say("Gespeichert", "ok");
      } catch (err) { dirty = true; say("Keine Verbindung, noch nicht gespeichert", "err"); break; }
    }
    saving = false;
  }
  window.addEventListener("kl-ui", (ev) => {  // vom Server: andere Show geladen oder an einem anderen Rechner geändert
    defaultHelp = ev.detail.panel_help;
    if (dirty && !saving) { flush(); return; }                  // nach einem Verbindungsabbruch nachholen
    if (dirty || saving || drag) return;
    if (panel && JSON.stringify(panel) === JSON.stringify(ev.detail.panel)) { if (isOpen()) draw(); return; }
    panel = ev.detail.panel; undo = []; redo = []; lastKey = "";
    if (selected !== null && !current()) selected = null;
    if (isOpen()) { draw(); form(); }
  });

  // ---------------------------------------------------------------- Belegung
  function label(e) {
    if (e.label || e.kind === "text" || isShape(e)) return e.label;
    if (e.action === "grandmaster") return "Helligkeit";
    if (e.action === "alloff") return "Alles aus";
    if (e.action === "command") return e.ref;
    if (isOverwrite(e)) { const p = e.source && presetOf(e.source); return (p && p.label) || ("Preset " + (e.source || "")).trim(); }
    const fixed = hasCue(e) && e.cue && cueOptions(e.ref).find(c => c[0] === e.cue);
    if (fixed) return fixed[1];
    const o = { sequence: seqOf, macro: macroOf, group: groupOf, preset: presetOf, speed: speedOf }[e.action](e.ref);
    return (o && o.label) || (e.action === "preset" ? "Farbe" : { sequence: "Sequenz ", macro: "Makro ", group: "Gruppe ", speed: "Speed " }[e.action] + e.ref);
  }
  const isOverwrite = (e) => e.kind === "button" && e.action === "preset";
  const hasCue = (e) => e.kind === "button" && e.action === "sequence" && ["go", "toggle", "goto"].includes(e.function);
  const cueOptions = (ref) => (seqOf(ref) ? seqOf(ref).cues : []).map(c => [String(c.number), c.label || "Cue " + c.number, c.color || ""]);
  const cueChoices = (ref, cue) => {
    const opts = cueOptions(ref).map(c => [c[0], c[0] + " " + c[1]]);
    if (cue && !opts.some(o => o[0] === cue)) opts.push([cue, `Cue ${cue} (gibt es nicht)`]);
    return opts;
  };
  function appearance(e) {      // wie PanelControl._color, ohne die laufende Cue
    const s = e.action === "sequence" && seqOf(e.ref), cue = s && hasCue(e) && s.cues.find(c => String(c.number) === e.cue);
    return cue && cue.color || s && s.color || "";
  }
  function problem(e) {
    if (e.action === "sequence") {
      const s = seqOf(e.ref);
      if (!e.ref || !s || !s.cues.length) return !e.ref ? "nicht belegt" : !s ? `Sequenz ${e.ref} gibt es nicht` : `Sequenz ${e.ref} hat keine Cues`;
      if (e.kind === "button" && e.function === "goto" && !e.cue) return "Cue fehlt";
      return hasCue(e) && e.cue && !s.cues.some(c => String(c.number) === e.cue) ? `Cue ${e.cue} gibt es nicht` : "";
    }
    if (e.action === "macro") return !e.ref ? "nicht belegt" : macroOf(e.ref) ? "" : `Makro ${e.ref} gibt es nicht`;
    if (e.action === "group") return !e.ref ? "nicht belegt" : groupOf(e.ref) ? "" : `Gruppe ${e.ref} gibt es nicht`;
    if (e.action === "speed") return !e.ref ? "nicht belegt" : speedOf(e.ref) ? "" : `Speed Master ${e.ref} gibt es nicht`;
    if (isOverwrite(e)) return !e.source ? "nicht belegt" : !presetOf(e.source) ? `Preset ${e.source} gibt es nicht` : e.ref ? "" : "Ziel fehlt";
    if (e.action === "preset") return e.ref ? "" : "nicht belegt";
    return e.action === "command" && !e.ref.trim() ? "nicht belegt" : "";
  }
  const pool = (action) => (refOptions(action) || []).filter(o => action !== "preset" || o[0].startsWith("4."));
  function firstRef(kind, action, self) {     // möglichst ein Objekt, das noch kein anderes Element dieser Art hat
    if (action === "speed") return mainSpeed();
    const used = allElements().filter(e => e !== self && e.kind === kind && e.action === action).map(e => e.ref);
    let opts = pool(action).map(o => o[0]);
    if (kind === "select") opts = opts.filter(r => cueOptions(r).length > 1).concat(opts);      // hier lohnt es sich
    return opts.find(r => !used.includes(r)) || opts[0] || "";
  }

  // ---------------------------------------------------------------- Fläche
  function showColor(n, e) {                  // wie auf der Bedienseite: was gerade im Preset steht
    const colors = (state && state.panel_colors && state.panel_colors[e.ref]) || [];
    PanelView.setColor(n, colors.length === 1 ? colors[0] : null);
    PanelView.setColors(n, colors, !!e.readonly);
  }
  function showSource(n, e) {                 // ohne eigene Farbe: die Farbe, die der Button ins Preset schreibt
    const colors = (state && state.panel_colors && state.panel_colors[e.source]) || [];
    PanelView.tint(n, !e.color && colors.length === 1 ? colors[0] : "");
  }
  window.addEventListener("kl-state", () => {
    if (!isOpen() || !panel || drag) return;
    sheet().elements.filter(isOverwrite).forEach(e => { const n = stage.querySelector(`[data-id="${e.id}"]`); if (n) showSource(n, e); });
    stage.querySelectorAll(".pe-color").forEach(n => {
      const e = sheet().elements.find(o => o.id === +n.dataset.id); if (e) showColor(n, e);
    });
  });
  function draw() {
    if (!isOpen()) return;
    stage.className = "pstage" + (snap ? " grid" : "");
    stage.style.width = panel.width + "px"; stage.style.height = panel.height + "px";
    stage.textContent = "";
    sheet().elements.forEach(e => {
      const n = PanelView.create(Object.assign({}, e, { label: label(e), options: [["", "Aus"], ...cueOptions(e.ref)], bpm: e.action === "speed" ? [e.low, e.high] : null }), false);
      if (e.action === "sequence") PanelView.tint(n, appearance(e));
      if (isOverwrite(e)) showSource(n, e);
      if (e.kind === "fader") PanelView.setValue(n, e.action !== "speed" ? 70 : speedOf(e.ref) ? speedOf(e.ref).bpm : e.low);
      if (e.kind === "color") showColor(n, e);
      if (e.kind === "button" && e.action === "speed" && speedOf(e.ref)) PanelView.setTempo(n, speedOf(e.ref).bpm);
      if (problem(e)) n.append(el("span", "unset", problem(e)));
      n.classList.toggle("sel", e.id === selected);
      if (e.id === selected) n.append(el("i", "grip"));
      n.addEventListener("pointerdown", (ev) => startDrag(ev, e, n));
      stage.append(n);
    });
    area.querySelector(".dempty").classList.toggle("hidden", sheet().elements.length > 0);
    drawTabs();
    undoBtn.disabled = !undo.length; redoBtn.disabled = !redo.length;
    fit();
  }
  function drawTabs() {
    tabs.textContent = ""; tabs.append(...panel.pages.map(s => {
      const b = el("button", s === sheet() ? "on" : "", sheetName(s));
      b.addEventListener("click", () => openSheet(s.id));
      if (panel.pages.length > 1) { b.title = "Ziehen ändert die Reihenfolge"; b.addEventListener("pointerdown", ev => dragTab(ev, s, b)); }
      return b;
    }));
    const plus = el("button", "", "+ Seite"); plus.addEventListener("click", addSheet); tabs.append(plus);
  }
  function dragTab(ev, s, b) {
    if (ev.button !== 0 || drag) return;
    drag = true;
    const x = ev.clientX, y = ev.clientY, nodes = Array.from(tabs.children).slice(0, -1);      // ohne „+ Seite“
    const order = panel.pages.map((o, i) => ({ o, n: nodes[i] }));
    let moved = false;
    b.setPointerCapture(ev.pointerId);
    const move = (mv) => {
      if (!moved && Math.hypot(mv.clientX - x, mv.clientY - y) < 8) return;                     // ein Tipp verschiebt nichts
      moved = true; b.classList.add("drag");
      const from = order.findIndex(t => t.n === b), me = b.getBoundingClientRect();
      const to = order.findIndex(({ n }) => {
        const r = n.getBoundingClientRect();
        if (n === b || mv.clientX < r.left || mv.clientX > r.right || mv.clientY < r.top || mv.clientY > r.bottom) return false;
        if (Math.abs(r.top - me.top) > 4) return true;
        return r.left > me.left ? mv.clientX > r.right - me.width : mv.clientX < r.left + me.width;   // sonst springen breite Reiter hin und her
      });
      if (to < 0) return;
      order.splice(to, 0, order.splice(from, 1)[0]);
      // Nur die anderen Reiter umhängen: der gezogene verlöre sonst den Finger
      order.slice(0, to).forEach(t => tabs.insertBefore(t.n, b));
      order.slice(to + 1).forEach(t => tabs.insertBefore(t.n, tabs.lastChild));
    };
    const up = () => {
      drag = false;
      b.removeEventListener("pointermove", move); b.removeEventListener("lostpointercapture", up);
      if (!moved) return;
      sheetId = s.id; selected = null;
      change(() => { panel.pages = order.map(t => t.o); });
      draw(); form();
    };
    b.addEventListener("pointermove", move);
    b.addEventListener("lostpointercapture", up);
  }
  function openSheet(id) { sheetId = id; selected = null; draw(); form(); }
  function addSheet() {
    const id = Math.max(...panel.pages.map(s => s.id)) + 1;
    change(() => panel.pages.push({ id, name: "Seite " + (panel.pages.length + 1), elements: [] }));
    openSheet(id);
  }
  function removeSheet() {
    const s = sheet();
    change(() => { panel.pages = panel.pages.filter(o => o !== s); });
    openSheet(panel.pages[0].id);
  }
  function moveSheet(d) {
    const s = sheet(), i = panel.pages.indexOf(s), j = i + d;
    if (j < 0 || j >= panel.pages.length) return;
    change(() => { panel.pages.splice(i, 1); panel.pages.splice(j, 0, s); });
  }
  function fit() {
    if (!isOpen()) return;
    const w = area.clientWidth - 40, h = area.clientHeight - 40;
    scale = Math.max(.05, Math.min(w / panel.width, h / panel.height));
    stage.style.transform = `translate(${20 + (w - panel.width * scale) / 2}px, ${20 + (h - panel.height * scale) / 2}px) scale(${scale})`;
  }
  function select(id) {
    selected = id;
    stage.querySelectorAll(".pe").forEach(n => {
      const on = +n.dataset.id === id, grip = n.querySelector(".grip");
      n.classList.toggle("sel", on);
      if (on && !grip) n.append(el("i", "grip")); else if (!on && grip) grip.remove();
    });
    form(); page.focus({ preventScroll: true });
  }

  function startDrag(ev, e, n) {
    if (ev.button !== 0 || drag) return;
    ev.preventDefault(); ev.stopPropagation();
    const resize = ev.target.classList.contains("grip");
    if (selected !== e.id) select(e.id); else page.focus({ preventScroll: true });
    drag = true;
    const before = JSON.stringify(panel), s = { x: ev.clientX, y: ev.clientY, ex: e.x, ey: e.y, ew: e.w, eh: e.h };
    let moved = false;
    n.setPointerCapture(ev.pointerId);
    const move = (mv) => {
      if (!moved && Math.hypot(mv.clientX - s.x, mv.clientY - s.y) < 4) return;   // ein Klick verschiebt nichts
      moved = true;
      const dx = (mv.clientX - s.x) / scale, dy = (mv.clientY - s.y) / scale;
      if (resize) {
        e.w = clamp(round(s.ex + s.ew + dx) - s.ex, 40, panel.width - e.x);
        e.h = clamp(round(s.ey + s.eh + dy) - s.ey, 40, panel.height - e.y);
      } else {
        e.x = clamp(round(s.ex + dx), 0, panel.width - e.w);
        e.y = clamp(round(s.ey + dy), 0, panel.height - e.h);
      }
      PanelView.place(n, e);
    };
    const up = () => {
      drag = false;
      n.removeEventListener("pointermove", move); n.removeEventListener("lostpointercapture", up);
      if (JSON.stringify(panel) !== before) { remember(before); draw(); form(); save(); }
    };
    n.addEventListener("pointermove", move);
    n.addEventListener("lostpointercapture", up);
  }

  // ---------------------------------------------------------------- Elemente
  function freeSpot(kind, w, h) {
    const gap = 40, same = sheet().elements.filter(o => o.kind === kind), last = same[same.length - 1];
    const free = (x, y) => x + w <= panel.width && y + h <= panel.height
      && sheet().elements.every(o => isShape(o) || kind === "line" || kind === "rect" || x >= o.x + o.w + GRID || o.x >= x + w + GRID || y >= o.y + o.h + GRID || o.y >= y + h + GRID);
    if (last) {                               // möglichst in der Reihe weiter, sonst eine Reihe tiefer
      const next = [[last.x + last.w + GRID, last.y], [Math.min(...same.map(o => o.x)), last.y + last.h + GRID]].find(c => free(...c));
      if (next) return next;
    }
    for (let y = gap; y + h <= panel.height; y += GRID) for (let x = gap; x + w <= panel.width; x += GRID)
      if (free(x, y)) return [x, y];
    return [gap, gap];
  }
  function insert(e) {
    e.id = Math.max(0, ...allElements().map(o => o.id)) + 1;
    [e.x, e.y] = freeSpot(e.kind, e.w, e.h);
    change(() => sheet().elements.push(e));
    select(e.id);
  }
  function add(kind) {
    const [w, h, size] = { button: [300, 180, 36], fader: [180, 480, 30], text: [500, 80, 44], color: [460, 340, 30], select: [460, 160, 36], line: [500, 40, 36], rect: [500, 400, 36] }[kind];
    const action = { text: "", line: "", rect: "", color: "preset", button: "sequence", fader: "sequence", select: "sequence" }[kind];
    insert({ id: 0, kind, x: 0, y: 0, w, h, action, ref: action && firstRef(kind, action), function: "toggle", solo: false,
             autostart: true, label: kind === "text" ? "Neuer Text" : "", color: "", size, align: kind === "text" ? "left" : "center", feedback: "", extras: [], cue: "", stroke: isShape({ kind }) ? 6 : 0, low: 0, high: 225 });
  }
  function duplicate() { const e = current(); if (e) insert(JSON.parse(JSON.stringify(e))); }
  function remove() {
    if (!current()) return;
    const id = selected; selected = null;
    change(() => { sheet().elements = sheet().elements.filter(o => o.id !== id); }); form();
  }
  function toFront() {
    const e = current();
    change(() => { sheet().elements = [...sheet().elements.filter(o => o !== e), e]; });
  }

  // ---------------------------------------------------------------- Eigenschaften
  function bind(input, key, set) {
    input.addEventListener(input.matches("select, [type=checkbox]") ? "change" : "input",
      () => change(() => set(input.type === "checkbox" ? input.checked : input.value), key));
    return input;
  }
  function area2(value, placeholder, cls) {
    const t = el("textarea", cls); t.value = value; t.placeholder = placeholder || ""; return t;
  }
  function check(parent, text, value, set) {
    const l = el("label", "stoggle"), i = el("input"); i.type = "checkbox"; i.checked = value;
    l.append(i, el("span", "", text)); parent.append(l); bind(i, "", set);
  }
  function number(parent, name, get, lo, hi, set) {      // hängt eine Grenze von einem anderen Feld ab, ist sie eine Funktion
    const at = (v) => typeof v === "function" ? v() : v;
    const i = field(parent, name, numInput(get(), at(lo), at(hi)));
    i.addEventListener("input", () => { if (i.value !== "" && +i.value >= at(lo) && +i.value <= at(hi)) change(() => set(Math.round(+i.value)), name); });
    i.addEventListener("change", () => {      // beim Verlassen auf den erlaubten Bereich begrenzen
      if (i.value !== "") change(() => set(Math.round(clamp(+i.value, at(lo), at(hi)))), name);
      i.value = get();
    });
  }

  function form() {
    if (!isOpen()) return;
    props.textContent = "";
    const e = current();
    if (e) elementForm(e); else pageForm();
  }

  function pageForm() {
    const s = sheet(), row = el("div", "two");
    props.append(el("h3", "", "Diese Seite"));
    bind(field(props, "Name im Balken", textInput(s.name, sheetName(s))), "sheet", v => { s.name = v; });
    [["Nach links", () => moveSheet(-1)], ["Nach rechts", () => moveSheet(1)], ["Seite löschen", removeSheet, "danger"]].forEach(([t, fn, cls]) => {
      const b = el("button", cls || "", t); b.disabled = panel.pages.length < 2; b.addEventListener("click", fn); row.append(b);
    });
    if (panel.pages.length > 1) props.append(row, el("p", "", "Die Reiter oben lassen sich auch ziehen. Auf der Bedienseite stehen sie in derselben Reihenfolge."));
    else props.append(el("p", "", "Ab zwei Seiten stehen die Seiten auf der Bedienseite oben im Balken zum Umschalten."));
    props.append(el("h3", "", "Ganze Bedienseite"));
    bind(field(props, "Titel", textInput(panel.title, "Licht")), "title", v => { panel.title = v; });
    const now = panel.width + "x" + panel.height;
    const formats = FORMATS.some(f => f[0] === now) ? FORMATS : [...FORMATS, [now, now]];
    bind(field(props, "Format", selectInput(formats, now)), "", v => {
      const [w, h] = v.split("x").map(Number), kx = w / panel.width, ky = h / panel.height;
      panel.width = w; panel.height = h;
      allElements().forEach(o => {            // Anordnung bleibt erhalten, gestreckt auf die neue Fläche
        o.w = clamp(Math.round(o.w * kx), 40, w); o.h = clamp(Math.round(o.h * ky), 40, h);
        o.x = clamp(Math.round(o.x * kx), 0, w - o.w); o.y = clamp(Math.round(o.y * ky), 0, h - o.h);
      });
    });
    bind(field(props, "Text hinter „Hilfe“ (leer = Standardtext)", area2(panel.help, defaultHelp, "long")), "help", v => { panel.help = v; });
    props.append(el("p", "", "Adresse für Handy und Tablet im selben Netzwerk:"));
    addresses.forEach(a => props.append(el("div", "addr", a)));
    props.append(el("p", "", "Die Seite zeigt nur diese Elemente. Die normale Oberfläche ist ohne Passwort unter derselben Adresse ohne „/bedienung“ erreichbar."));
  }

  function elementForm(e) {
    props.append(el("h3", "", NAMES[e.kind]));
    if (e.kind === "text") {
      bind(field(props, "Text", area2(e.label)), "label", v => { e.label = v; });
      bind(field(props, "Ausrichtung", selectInput([["left", "Links"], ["center", "Mitte"], ["right", "Rechts"]], e.align)), "", v => { e.align = v; });
    } else if (isShape(e)) {
      shapeForm(e);
    } else if (e.kind === "color") {
      colorForm(e);
      bind(field(props, "Beschriftung (leer = automatisch)", area2(e.label, label(Object.assign({}, e, { label: "" })))), "label", v => { e.label = v; });
    } else if (e.kind === "select") {
      targetForm(e);
      bind(field(props, "Beschriftung (leer = automatisch)", area2(e.label, label(Object.assign({}, e, { label: "" })))), "label", v => { e.label = v; });
    } else {
      const action = field(props, e.kind === "button" ? "Löst aus" : "Regelt", selectInput(ACTIONS[e.kind], e.action));
      action.addEventListener("change", () => {
        change(() => { e.action = action.value; e.source = ""; e.ref = !isOverwrite(e) && pool(e.action).length ? firstRef(e.kind, e.action, e) : ""; }); form();
      });
      targetForm(e);
      if (e.kind === "button" && e.action !== "speed") extrasForm(e);
      bind(field(props, "Beschriftung (leer = automatisch)", area2(e.label, label(Object.assign({}, e, { label: "" })))), "label", v => { e.label = v; });
    }
    if (!isShape(e)) sizeForm(e);
    if (e.kind !== "color") {
      const colors = el("div"); props.append(colors);
      const color = swatches(colors, e.color);
      if (e.action === "sequence") colors.append(el("p", "hint", "„–“ zeigt die Appearance der Sequenz oder ihrer Cue"));
      colors.addEventListener("click", () => change(() => { e.color = color(); }));
    }
    if (e.kind === "button" && e.action !== "speed") feedbackForm(e);
    if (panel.pages.length > 1) {
      const to = field(props, "Liegt auf", selectInput(panel.pages.map(s => [String(s.id), sheetName(s)]), String(sheet().id)));
      to.addEventListener("change", () => {
        const id = e.id;
        change(() => { sheet().elements = sheet().elements.filter(o => o !== e); panel.pages.find(s => s.id === +to.value).elements.push(e); });
        openSheet(+to.value); select(id);
      });
    }
    const four = el("div", "four"); props.append(four);
    number(four, "Links", () => e.x, 0, panel.width - e.w, v => { e.x = Math.min(v, panel.width - e.w); });
    number(four, "Oben", () => e.y, 0, panel.height - e.h, v => { e.y = Math.min(v, panel.height - e.h); });
    number(four, "Breite", () => e.w, 40, panel.width, v => { e.w = v; e.x = Math.min(e.x, panel.width - v); });
    number(four, "Höhe", () => e.h, 40, panel.height, v => { e.h = v; e.y = Math.min(e.y, panel.height - v); });
    const two = el("div", "two"); props.append(two);
    [["Duplizieren", duplicate], ["Nach vorne", toFront], ["Löschen", remove, "danger"]].forEach(([t, fn, cls]) => {
      const b = el("button", cls || "", t); b.addEventListener("click", fn); two.append(b);
    });
  }

  function shapeForm(e) {
    if (e.kind === "rect") {
      const look = field(props, "Aussehen", selectInput([["line", "Rahmen"], ["fill", "Gefüllte Fläche"]], e.stroke ? "line" : "fill"));
      look.addEventListener("change", () => { change(() => { e.stroke = look.value === "line" ? 6 : 0; }); form(); });
    }
    if (e.stroke) number(props, "Strichstärke", () => e.stroke, 1, 40, v => { e.stroke = v; });
    if (e.kind === "line") {
      const turn = el("button", "", "Drehen"); props.append(turn);
      turn.addEventListener("click", () => {
        change(() => {
          const w = Math.min(e.h, panel.width), h = Math.min(e.w, panel.height);
          e.x = clamp(e.x, 0, panel.width - w); e.y = clamp(e.y, 0, panel.height - h); e.w = w; e.h = h;
        });
        form();
      });
    }
    props.append(el("p", "", "Nur zum Gliedern: liegt immer hinter den anderen Elementen und reagiert nicht auf Tippen."));
  }

  function sizeForm(e) {
    const box = el("div", "dsize"); props.append(box);
    number(box, "Schriftgröße", () => e.size, 10, 300, v => { e.size = v; });
    const input = box.querySelector("input"), set = (v) => { change(() => { e.size = clamp(v, 10, 300); }, "size"); input.value = e.size; };
    [["A−", -4, "Kleiner"], ["A+", 4, "Größer"]].forEach(([t, d, title]) => {
      const b = el("button", "", t); b.title = title; b.addEventListener("click", () => set(e.size + d)); box.append(b);
    });
    const all = el("button", "dall", `Größe für alle ${{ button: "Buttons", fader: "Fader", text: "Texte", color: "Farbfelder", select: "Dropdowns" }[e.kind]} übernehmen`);
    all.addEventListener("click", () => change(() => allElements().filter(o => o.kind === e.kind).forEach(o => { o.size = e.size; })));
    if (allElements().filter(o => o.kind === e.kind).length > 1) props.append(all);
  }

  function extrasForm(e) {                     // der Server lässt „extras“ weg, solange es keine gibt
    const list = e.extras || [], own = e.action === "sequence" ? e.ref : "";
    const seqs = pool("sequence").filter(o => o[0] !== own);
    const edit = (fn) => { change(() => { const l = (e.extras || []).map(x => Object.assign({}, x)); fn(l); e.extras = l; }); form(); };
    props.append(el("h3", "", "Schaltet zusätzlich"));
    list.forEach((x, i) => {
      const row = el("div", "dextra"), opts = seqs.slice();
      if (x.function === "preset") { presetRow(row, x, i, edit); return; }
      if (!opts.some(o => o[0] === x.ref)) opts.push([x.ref, x.ref + (x.ref === own ? " (eigene Sequenz, ohne Wirkung)" : " (gibt es nicht)")]);
      const s = selectInput(opts, x.ref), f = selectInput(EXTRAS, x.function), del = el("button", "", "✕");
      s.setAttribute("aria-label", "Sequenz"); f.setAttribute("aria-label", "Aktion"); del.title = "Entfernen"; del.setAttribute("aria-label", "Entfernen");
      const first = (ref) => (cueOptions(ref)[0] || ["1"])[0];
      s.addEventListener("change", () => edit(l => { l[i].ref = s.value; if (l[i].function === "goto") l[i].cue = first(s.value); }));
      f.addEventListener("change", () => edit(l => { l[i].function = f.value; if (f.value === "goto") l[i].cue = first(x.ref); else delete l[i].cue; }));
      del.addEventListener("click", () => edit(l => { l.splice(i, 1); }));
      row.append(s, f, del); props.append(row);
      if (x.function === "goto") {
        const c = selectInput(cueChoices(x.ref, x.cue), x.cue); c.className = "dcue"; c.setAttribute("aria-label", "Cue");
        c.addEventListener("change", () => edit(l => { l[i].cue = c.value; })); row.append(c);
      }
    });
    const free = seqs.find(o => !list.some(x => x.ref === o[0])), more = el("button", "", "+ Andere Sequenz");
    more.disabled = !free;
    more.addEventListener("click", () => edit(l => { l.push({ ref: free[0], function: "off" }); }));
    const presets = refOptions("preset") || [], over = el("button", "", "+ Preset überschreiben");
    over.disabled = !presets.length;
    over.addEventListener("click", () => edit(l => { l.push({ ref: "", function: "preset", source: (pool("preset")[0] || presets[0])[0] }); }));
    props.append(more, over);
    if (!list.length) return;
    props.append(el("p", "", e.action !== "sequence" ? "Passiert bei jedem Tippen."
      : e.function === "toggle" ? "Passiert beim Einschalten. Beim Ausschalten der Taste bleibt alles andere, wie es ist."
      : ["temp", "flash", "swap"].includes(e.function) ? "Passiert beim Drücken. Loslassen ändert daran nichts."
      : "Passiert bei jedem Tippen."));
  }

  function presetRow(row, x, i, edit) {       // Zusatz: ein Preset überschreibt ein anderes
    const s = selectInput(sourceOptions(x.source), x.source), t = selectInput(targetOptions(x.source, x.ref), x.ref), del = el("button", "", "✕");
    s.className = "dfrom"; t.className = "dcue"; del.title = "Entfernen"; del.setAttribute("aria-label", "Entfernen");
    s.setAttribute("aria-label", "Dieses Preset"); t.setAttribute("aria-label", "überschreibt dieses Preset");
    s.addEventListener("change", () => edit(l => { l[i].source = s.value; if (!canOverwrite(s.value, l[i].ref)) l[i].ref = ""; }));
    t.addEventListener("change", () => edit(l => { l[i].ref = t.value; }));
    del.addEventListener("click", () => edit(l => { l.splice(i, 1); }));
    row.append(s, del, el("small", "dcue", "überschreibt"), t); props.append(row);
  }

  function feedbackForm(e) {
    const [seq, cue] = e.feedback.split(":"), own = e.action === "sequence";
    const opts = [["", own ? hasCue(e) && e.cue ? "die eigene Cue" : "die eigene Sequenz" : isOverwrite(e) ? "solange beide Presets gleich sind" : "leuchtet nie"], ...pool("sequence")];
    if (seq && !opts.some(o => o[0] === seq)) opts.push([seq, seq + " (gibt es nicht)"]);
    const s = bind(field(props, "Leuchtet, solange diese Sequenz läuft", selectInput(opts, seq)), "", v => { e.feedback = v; });
    s.addEventListener("change", form);
    const cues = seq && seqOf(seq) ? seqOf(seq).cues : [];
    if (!cues.length) return;
    const copts = [["", "bei jeder Cue"], ...cues.map(c => [String(c.number), `nur bei Cue ${c.number} ${c.label || ""}`])];
    if (cue && !copts.some(o => o[0] === cue)) copts.push([cue, `Cue ${cue} (gibt es nicht)`]);
    bind(field(props, "Cue", selectInput(copts, cue || "")), "", v => { e.feedback = seq + (v ? ":" + v : ""); });
  }

  function colorForm(e) {
    const opts = pool("preset"), used = allElements().filter(o => o.kind === "color").map(o => +o.ref.slice(2));
    const free = "4." + (Math.max(0, ...used, ...opts.map(o => +o[0].slice(2))) + 1);
    if (e.ref && !opts.some(o => o[0] === e.ref)) opts.push([e.ref, e.ref + " (wird beim ersten Antippen angelegt)"]);
    else opts.push([free, free + " neu anlegen, mit allen Farblampen"]);
    if (!e.ref) opts.unshift(["", "Bitte wählen"]);
    bind(field(props, "Color-Preset", selectInput(opts, e.ref)), "", v => { e.ref = v; }).addEventListener("change", form);
    check(props, "Nur anzeigen: zeigt die Farbe aus dem Preset, lässt sich aber nicht antippen", !!e.readonly, v => { e.readonly = v; setTimeout(form); });
    if (!e.ref || e.readonly) return;
    const info = el("p", "", "Alle Cues, die diesem Preset folgen, ändern beim Antippen ihre Farbe mit."), more = el("button");
    props.append(info, more); more.style.display = "none";
    const ask = async (method) => {
      let d;
      try { d = await api(method, `/api/presets/${e.ref}/cues`); } catch (err) { return; }
      if (!d.ok) return;
      const n = (k) => k === 1 ? "1 Cue" : k + " Cues";
      info.textContent = d.linked ? `${n(d.linked)} ${d.linked === 1 ? "folgt" : "folgen"} diesem Preset und ${d.linked === 1 ? "ändert" : "ändern"} beim Antippen die Farbe mit.`
        : `Noch folgt keine Cue diesem Preset. Wende es beim Programmieren an („At Preset ${e.ref}“) und speichere damit die Cue.`;
      if (d.similar) info.textContent += ` ${n(d.similar)} ${d.similar === 1 ? "hat" : "haben"} genau diese Farben, aber fest gespeichert.`;
      more.textContent = `${n(d.similar)} mit dem Preset verknüpfen`; more.style.display = d.similar ? "" : "none";
    };
    more.addEventListener("click", () => ask("POST"));
    ask("GET");
  }

  function targetForm(e) {
    if (e.action === "command") {
      bind(field(props, "Befehl", textInput(e.ref, "z. B. Go Sequence 3")), "ref", v => { e.ref = v; });
    } else if (["sequence", "macro", "group", "speed"].includes(e.action)) {
      const opts = pool(e.action), what = { sequence: "Sequenz", macro: "Makro", group: "Gruppe", speed: "Speed Master" }[e.action];
      if (!opts.some(o => o[0] === e.ref)) opts.unshift([e.ref, e.ref ? e.ref + " (gibt es nicht)" : opts.length ? "Bitte wählen" : `Noch kein Objekt „${what}“ in der Show`]);
      bind(field(props, what, selectInput(opts, e.ref)), "", v => { e.ref = v; e.cue = e.function === "goto" ? (cueOptions(v)[0] || [""])[0] : ""; }).addEventListener("change", form);
    }
    if (isOverwrite(e)) {
      bind(field(props, "Dieses Preset", selectInput(sourceOptions(e.source), e.source || "")), "", v => {
        e.source = v; if (!canOverwrite(v, e.ref)) e.ref = "";
      }).addEventListener("change", form);
      if (e.source) bind(field(props, "überschreibt dieses Preset", selectInput(targetOptions(e.source, e.ref), e.ref)), "", v => { e.ref = v; }).addEventListener("change", form);
      props.append(el("p", "", OVERWRITE_HELP + " Die Taste leuchtet, solange beide Presets gleich sind."));
    }
    if (e.action === "speed" && e.kind === "fader") {
      const two = el("div", "two"); props.append(two);
      number(two, "Ganz unten (BPM)", () => e.low, 0, () => e.high - 1, v => { e.low = v; });
      number(two, "Ganz oben (BPM)", () => e.high, () => e.low + 1, 600, v => { e.high = v; });
      props.append(el("p", "", "Wirkt auf alle Sequenzen mit diesem Speed Master. Bei 0 BPM bleiben ihre Effekte stehen. Je kleiner der Bereich, desto genauer trifft man ein Tempo."));
    } else if (e.action === "speed") props.append(el("p", "", "Im Takt der Musik antippen, ab dem zweiten Mal gilt das Tempo. Es wirkt auf alle Sequenzen mit diesem Speed Master."));
    if (e.action === "group") props.append(el("p", "", "Begrenzt die Helligkeit aller Geräte der Gruppe, egal welche Sequenz läuft. 100 % ist die normale Stellung."));
    if (e.action !== "sequence") return;
    if (e.kind === "fader") {
      check(props, "Hochziehen startet die Sequenz, ganz unten schaltet sie aus", e.autostart, v => { e.autostart = v; });
      return;
    }
    if (e.kind === "select") {
      const n = cueOptions(e.ref).length;
      if (e.ref) props.append(el("p", "", n > 1 ? `Zeigt die ${n} Cues mit ihrem Namen zur Auswahl, dazu „Aus“. Die laufende Cue steht im Feld.`
        : "Diese Sequenz hat höchstens eine Cue. Ein Dropdown lohnt sich ab zwei."));
      return;
    }
    const fn = bind(field(props, "Beim Tippen", selectInput(ui.exec_functions.concat("goto").map(f => [f, FN_NAMES[f]]), e.function)), "", v => {
      e.function = v;
      if (v === "goto" && !e.cue) e.cue = (cueOptions(e.ref)[0] || [""])[0];
    });
    fn.addEventListener("change", form);
    const cues = hasCue(e) ? cueOptions(e.ref) : [], fixed = hasCue(e) && e.cue;
    if (cues.length > 1 || fixed) {
      const opts = [...(e.function === "goto" ? [] : [["", e.function === "go" ? "der Reihe nach" : "die erste"]]), ...cueChoices(e.ref, e.cue)];
      bind(field(props, "Startet Cue", selectInput(opts, e.cue || "")), "", v => { e.cue = v; }).addEventListener("change", form);
    }
    props.append(el("p", "", !fixed ? FN_HELP[e.function] : e.function !== "toggle" ? "Jedes Tippen startet diese Cue."
      : "Tippen startet diese Cue. Läuft sie schon, schaltet Tippen die Sequenz aus."));
    if (["toggle", "go", "top", "goto"].includes(e.function))
      check(props, "Schaltet dabei die Sequenzen der anderen Buttons aus (immer nur eine Szene)", e.solo, v => { e.solo = v; });
  }

  // ---------------------------------------------------------------- Fenster
  function build() {
    page.textContent = "";
    const bar = el("div", "dbar"), btn = (t, fn, title) => {
      const b = el("button", "", t); b.addEventListener("click", fn); if (title) b.title = title; bar.append(b); return b;
    };
    bar.append(el("h2", "", "Bedienseite"));
    btn("+ Button", () => add("button")); btn("+ Fader", () => add("fader")); btn("+ Text", () => add("text")); btn("+ Farbfeld", () => add("color")); btn("+ Dropdown", () => add("select"));
    btn("+ Linie", () => add("line")); btn("+ Rechteck", () => add("rect"));
    bar.append(el("span", "gap"));
    undoBtn = btn("Rückgängig", () => step(undo, redo), "Strg+Z"); redoBtn = btn("Wiederholen", () => step(redo, undo), "Strg+Y");
    const g = btn("Raster", () => { snap = !snap; g.classList.toggle("on", snap); draw(); }, "Elemente beim Ziehen am Raster einrasten");
    g.classList.toggle("on", snap);
    msg = el("span", "smsg dmsg"); msg.setAttribute("role", "status");
    const open = el("a", "", "Seite öffnen"); open.href = "/bedienung"; open.target = "_blank";
    bar.append(msg);
    qrBtn = btn("Ansicht auf User Tablet", openQr, "QR-Code für Handy und Tablet"); qrBtn.setAttribute("aria-haspopup", "dialog");
    bar.append(open); btn("Schließen", close);
    const body = el("div", "dbody");
    area = el("div", "darea"); props = el("div", "dprops"); stage = el("div", "pstage"); tabs = el("div", "dtabs");
    area.append(stage, el("p", "dempty", "Oben Button, Fader, Text oder ein anderes Element hinzufügen, dann an die gewünschte Stelle ziehen. Mit dem gelben Punkt an der Ecke änderst du die Größe."));
    area.addEventListener("pointerdown", () => { if (selected !== null) select(null); });
    body.append(area, props); page.append(bar, tabs, body);
    draw(); form();
  }
  async function loadAddresses() {            // am Rechner selbst steht oben nur „localhost“
    addresses = [location.origin + "/bedienung"];
    if (/^(localhost|127\.|\[::1\])/.test(location.hostname)) {
      try {
        const d = await (await fetch("/api/settings")).json();
        const port = location.port ? ":" + location.port : "";
        if (d.networks.length) addresses = d.networks.map(n => `http://${n.ip}${port}/bedienung`);
      } catch (err) { /* dann bleibt die eigene Adresse stehen */ }
    }
    if (isOpen() && !current() && !props.contains(document.activeElement)) form();
  }

  // ---------------------------------------------------------------- QR-Code der Bedienseite, der Server berechnet ihn
  function qrImage(rows) {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    const n = rows.length + 8;                // rundum vier helle Felder, sonst finden Kameras den Code nicht
    let d = "";
    rows.forEach((row, y) => [...row].forEach((c, x) => { if (c === "1") d += `M${x + 4} ${y + 4}h1v1h-1z`; }));
    svg.setAttribute("viewBox", `0 0 ${n} ${n}`); svg.setAttribute("shape-rendering", "crispEdges");
    svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "QR-Code");
    path.setAttribute("d", d); svg.append(path);
    return svg;
  }
  async function openQr() {
    const back = el("div", "qrback"), box = el("div", "qrbox"), code = el("div", "qrcode"), side = el("div", "qrside");
    const text = el("p", "", "Code wird geladen …"), url = el("p", "addr"), others = el("div", "qrothers"), shut = el("button", "", "Schließen");
    const closeQr = () => { back.remove(); qrBtn.focus(); };
    back.setAttribute("role", "dialog"); back.setAttribute("aria-modal", "true"); back.setAttribute("aria-label", "Ansicht auf User Tablet");
    text.setAttribute("role", "status"); code.classList.add("hidden");
    side.append(el("h3", "", "Ansicht auf User Tablet"), text, url, others, shut);
    box.append(code, side); back.append(box); page.append(back); shut.focus();
    shut.addEventListener("click", closeQr);
    back.addEventListener("click", (ev) => { if (ev.target === back) closeQr(); });
    back.addEventListener("keydown", (ev) => {  // Tasten gelten hier dem Fenster, nicht dem Designer dahinter
      ev.stopPropagation();
      if (ev.key === "Escape") closeQr();
      if (ev.key !== "Tab") return;
      const all = back.querySelectorAll("button"), last = all[all.length - 1], edge = ev.shiftKey ? all[0] : last;
      if (document.activeElement === edge) { ev.preventDefault(); (ev.shiftKey ? last : all[0]).focus(); }
    });
    let m;
    try {
      const r = await fetch("/api/panel/qr?origin=" + encodeURIComponent(location.origin));
      m = await r.json();
      if (!m.ok) throw new Error(m.msg);
    } catch (err) {
      text.textContent = "Der Code lässt sich gerade nicht laden. Prüfe, ob KellerLicht noch läuft, und öffne das Fenster noch einmal.";
      return;
    }
    const list = m.addresses;
    function show(i) {
      const a = list[i], drawn = a.rows.length > 0;
      code.textContent = ""; code.classList.toggle("hidden", !drawn);
      if (drawn) code.append(qrImage(a.rows));
      url.textContent = a.url;
      text.textContent = (drawn ? "Scanne den Code mit der Kamera des Tablets oder Handys. " : "Öffne diese Adresse auf dem Tablet oder Handy. ") +
        (m.remote ? "Danach fragt die Seite nach dem Passwort." : "Das Gerät muss im selben WLAN sein.");
      others.querySelectorAll("button").forEach((b, k) => { b.classList.toggle("on", k === i); b.setAttribute("aria-pressed", k === i); });
    }
    if (!list.length) {
      text.textContent = "Dieser Rechner ist in keinem Netzwerk. Verbinde ihn mit dem WLAN oder Router, in dem auch das Tablet ist.";
      return;
    }
    if (list.length > 1) {
      others.append(el("p", "", "Öffnet sich die Seite nicht? Dann nimm eine andere Adresse:"));
      list.forEach((a, i) => {
        const b = el("button", "", a.url.replace(/^https?:\/\/|\/bedienung$/g, ""));
        b.addEventListener("click", () => show(i)); others.append(b);
      });
    }
    show(0);
  }
  function open() {
    if (!panel) return;                       // noch keine Verbindung
    selected = null; sheetId = panel.pages[0].id; page.classList.remove("hidden"); build(); page.focus(); loadAddresses();
  }
  function close() { page.classList.add("hidden"); $("panelbtn").focus(); }
  $("panelbtn").addEventListener("click", () => isOpen() ? close() : open());
  window.addEventListener("resize", fit);

  page.addEventListener("keydown", (ev) => {
    if (ev.target.matches("input, select, textarea")) { if (ev.key === "Escape") page.focus(); return; }
    const mod = ev.ctrlKey || ev.metaKey, k = ev.key.toLowerCase(), e = current();
    if (k === "escape") { if (e) select(null); else close(); }
    else if (mod && k === "z") { ev.preventDefault(); if (ev.shiftKey) step(redo, undo); else step(undo, redo); }
    else if (mod && k === "y") { ev.preventDefault(); step(redo, undo); }
    else if (e && mod && k === "d") { ev.preventDefault(); duplicate(); }
    else if (e && (k === "delete" || k === "backspace")) { ev.preventDefault(); remove(); }
    else if (e && k.startsWith("arrow")) {
      ev.preventDefault();
      const d = snap && !ev.shiftKey ? GRID : 1, dx = { arrowleft: -d, arrowright: d }[k] || 0, dy = { arrowup: -d, arrowdown: d }[k] || 0;
      change(() => { e.x = clamp(e.x + dx, 0, panel.width - e.w); e.y = clamp(e.y + dy, 0, panel.height - e.h); }, "move"); form();
    }
  });
})();
