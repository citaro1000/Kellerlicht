"use strict";
// MIDI-Fenster: gezeichnetes AKAI LPK25. Taste anklicken oder am Gerät drücken, dann eine Funktion zuweisen.

(() => {
  const page = $("midi");
  const KINDS = ["executor", "sequence", "macro", "group", "preset", "command"];
  const KIND = Object.assign({}, KIND_NAMES, { executor: "Executor", sequence: "Sequenz" });
  const hasFunction = (kind) => kind === "executor" || kind === "sequence";
  const COLOR = { executor: "#ffb400", sequence: "#6cf06c", macro: "#ff6b6b", group: "#5aa9ff", preset: "#3fd6c0", command: "#c58bff" };
  const NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const KEYS = 25, LOWEST = 48;           // Grundstellung des LPK25: C3 bis C5
  const SUSTAIN = "cc:64";
  // Aufdruck über den Tasten (Zweitfunktionen des Geräts), hilft beim Wiederfinden
  const PRINT = ["1/4", "1/4T", "1/8", "1/8T", "1/16", "1/16T", "1/32", "1/32T", "", "UP", "DOWN", "INCL", "EXCL",
                 "ORDER", "RAND", "", "OCT 0", "OCT 1", "OCT 2", "OCT 3", "", "PROG1", "PROG2", "PROG3", "PROG4"];

  let status = null, map = {}, octave = 0, selected = null, dirty = false;
  const down = new Set();
  let picture, form, list, badge, deviceSelect, enabled, octaveText, signal;

  const isOpen = () => !page.classList.contains("hidden");
  const noteName = (n) => NOTES[n % 12] + (Math.floor(n / 12) - 1);
  const keyName = (key) => {
    const [kind, n] = key.split(":");
    return key === SUSTAIN ? "Sustain" : kind === "note" ? noteName(+n) : "Regler " + n;
  };
  function bindingText(b) {
    if (b.label) return b.label;
    // Name nur von der aktuellen Seite: der Executor gilt immer dort
    if (hasFunction(b.kind)) return `${elementText({ kind: b.kind, ref: b.ref })} ${FN_NAMES[b.function]}`;
    return elementText({ kind: b.kind, ref: b.ref });
  }

  // ---------------------------------------------------------------- Bild
  function svg(tag, attrs, text) {
    const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.entries(attrs).forEach(([k, v]) => e.setAttribute(k, v));
    if (text !== undefined) e.textContent = text;
    return e;
  }
  const cut = (s, n) => s.length > n ? s.slice(0, n - 1) + "…" : s;

  function pressable(node, key) {
    const b = map[key];
    node.dataset.key = key;
    node.setAttribute("tabindex", "0");
    node.setAttribute("role", "button");
    node.setAttribute("aria-label", keyName(key) + ": " + (b ? bindingText(b) : "frei"));
    node.append(svg("title", {}, keyName(key) + ": " + (b ? KIND[b.kind] + " " + bindingText(b) : "frei")));
    node.addEventListener("click", () => select(key));
    node.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(key); picture.querySelector(`[data-key="${key}"]`).focus(); }
    });
    return node;
  }

  function drawKey(i, x, black) {
    const note = LOWEST + 12 * octave + i, key = "note:" + note, b = map[key];
    const [w, h] = black ? [34, 172] : [59, 292];
    const g = pressable(svg("g", { class: "mkey " + (black ? "black" : "white") }), key);
    g.append(svg("rect", { class: "body", x, y: 78, width: w, height: h, rx: 4 }));
    if (black) g.append(svg("rect", { class: "edge", x: x + 3, y: 78, width: w - 6, height: h - 14, rx: 3 }));
    if (b) {
      g.append(svg("rect", { class: "mark", x: x + 4, y: 78 + h - 12, width: w - 8, height: 7, rx: 2, fill: COLOR[b.kind] }));
      const cx = x + w / 2, y = 78 + h - (black ? 20 : 38);
      g.append(svg("text", { class: "func", x: cx, y, transform: `rotate(-90 ${cx} ${y})`, dy: ".35em" },
                   cut(bindingText(b), black ? 17 : 20)));
    }
    if (!black) g.append(svg("text", { class: "nname", x: x + w / 2, y: 78 + h - 20 }, noteName(note)));
    return g;
  }

  function drawButton(x, y, label, opts) {
    const g = svg("g", { class: "mbtn" });
    g.append(svg("text", { class: "blabel", x, y: y - 24 }, label),
             svg("circle", { class: "body", cx: x, cy: y, r: 17 }));
    if (opts.key) {
      pressable(g, opts.key);
      const b = map[opts.key];
      if (b) g.append(svg("circle", { class: "mark", cx: x, cy: y, r: 8, fill: COLOR[b.kind] }));
    } else if (opts.click) {
      g.setAttribute("tabindex", "0"); g.setAttribute("role", "button"); g.setAttribute("aria-label", opts.title);
      g.append(svg("title", {}, opts.title));
      g.addEventListener("click", opts.click);
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); opts.click(); } });
    } else {
      g.classList.add("inert");
      g.append(svg("title", {}, "Steuert nur das Keyboard selbst und lässt sich nicht belegen"));
    }
    return g;
  }

  function draw() {
    const s = svg("svg", { viewBox: "0 0 1084 392", class: "lpk", role: "group", "aria-label": "AKAI LPK25" });
    s.append(svg("rect", { class: "case", x: 2, y: 2, width: 1080, height: 388, rx: 20 }),
             svg("text", { class: "model", x: 28, y: 62 }, "LPK25"),
             svg("path", { class: "bracket", d: "M30 122 v-8 h118 v8" }),
             svg("text", { class: "blabel", x: 89, y: 104 }, "ARPEGGIATOR"));
    s.append(drawButton(54, 168, "ARP ON/OFF", {}), drawButton(124, 168, "TAP TEMPO", {}),
             drawButton(54, 248, "SUSTAIN", { key: SUSTAIN }), drawButton(124, 248, "PROGRAM", {}),
             drawButton(54, 328, "OCTAVE −", { title: "Eine Oktave tiefer anzeigen", click: () => setOctave(octave - 1) }),
             drawButton(124, 328, "OCTAVE +", { title: "Eine Oktave höher anzeigen", click: () => setOctave(octave + 1) }));
    const whites = [], blacks = [];
    let x = 172;
    for (let i = 0; i < KEYS; i++) {
      const black = NOTES[i % 12].length > 1;
      const kx = black ? x - 17.5 : x;
      (black ? blacks : whites).push(drawKey(i, kx, black));
      s.append(svg("text", { class: "print", x: kx + (black ? 17 : 29.5), y: black ? 50 : 68 }, PRINT[i]));
      if (!black) x += 60;
    }
    s.append(...whites, ...blacks);     // schwarze Tasten liegen oben
    picture.replaceChildren(s);
    octaveText.textContent = `${noteName(LOWEST + 12 * octave)} bis ${noteName(LOWEST + 12 * octave + KEYS - 1)}`
      + (octave ? ` (Oktave ${octave > 0 ? "+" : "−"}${Math.abs(octave)})` : " (Grundstellung)");
    mark();
  }
  function mark() {
    picture.querySelectorAll("[data-key]").forEach(n => {
      n.classList.toggle("sel", n.dataset.key === selected);
      n.classList.toggle("down", down.has(n.dataset.key));
    });
  }
  function setOctave(o) { octave = Math.max(-4, Math.min(4, o)); draw(); }
  function showKey(key) {               // Oktave so verschieben, dass die Taste im Bild liegt
    const [kind, n] = key.split(":");
    if (kind !== "note") return;
    const low = LOWEST + 12 * octave;
    if (+n < low) setOctave(octave - Math.ceil((low - n) / 12));
    else if (+n >= low + KEYS) setOctave(octave + Math.ceil((n - low - KEYS + 1) / 12));
  }

  // ---------------------------------------------------------------- Zuweisen
  function select(key) { selected = key; dirty = false; showKey(key); mark(); buildForm(); }

  function buildForm() {
    form.textContent = "";
    if (!selected) {
      form.append(el("h3", "", "Taste belegen"),
                  el("p", "shint", "Taste im Bild anklicken oder am Keyboard drücken."));
      return;
    }
    const key = selected, cur = map[key], start = cur || { kind: "executor", ref: "", function: "go", label: "" };
    form.append(el("h3", "", `Taste ${keyName(key)}`));
    const kind = field(form, "Funktion", selectInput(KINDS.map(k => [k, KIND[k]]), start.kind));
    const box = el("div", "mref"); form.append(box);
    let ref = () => "", fn = () => "go";
    const buildRef = () => {
      box.textContent = ""; fn = () => "go";
      const same = kind.value === start.kind;
      if (kind.value === "command") {
        const i = field(box, "Befehl", textInput(same ? start.ref : "", "z. B. Fixture 1 Thru 8 At Full"));
        ref = () => i.value.trim();
        return;
      }
      const opts = refOptions(kind.value);
      if (same && start.ref && !opts.some(o => o[0] === start.ref)) opts.push([start.ref, start.ref + " (gibt es nicht)"]);
      if (!opts.length) { box.append(el("p", "shint", "Davon gibt es in der Show noch nichts.")); ref = () => ""; return; }
      const s = field(box, "Objekt", selectInput(opts, same && start.ref ? start.ref : opts[0][0]));
      ref = () => s.value;
      if (hasFunction(kind.value)) {
        const f = field(box, "Beim Drücken", selectInput(ui.exec_functions.map(x => [x, FN_NAMES[x]]), same ? start.function : "go"));
        fn = () => f.value;
        box.append(el("small", "", "Temp: an, solange gedrückt. Flash: voll, solange gedrückt. Swap: wie Flash, alle anderen dunkel."
          + (kind.value === "executor" ? " Es gilt immer die aktuelle Seite." : "")));
      }
    };
    kind.addEventListener("change", buildRef); buildRef();
    const label = field(form, "Beschriftung (leer = automatisch)", textInput(start.label));
    form.oninput = () => { dirty = true; };

    const msg = el("div", "smsg err"); msg.setAttribute("role", "status");
    const bar = el("div", "row"), ok = el("button", "go", "Zuweisen");
    ok.addEventListener("click", async () => {
      if (!ref()) { msg.textContent = kind.value === "command" ? "Bitte einen Befehl eingeben." : "Bitte ein Objekt wählen."; return; }
      ok.disabled = true;
      try {
        const j = await api("PUT", "/api/midi/map/" + key, { kind: kind.value, ref: ref(), function: fn(), label: label.value.trim() });
        if (!j.ok) { msg.textContent = j.msg || "Speichern fehlgeschlagen"; return; }
        dirty = false; if (selected === key) buildForm();
      } catch (e) { msg.textContent = "Keine Verbindung zu KellerLicht"; }
      finally { ok.disabled = false; }
    });
    bar.append(ok);
    if (cur) {
      const tryIt = el("button", "", "Ausprobieren");
      tryIt.title = "Wirkt wie ein Druck auf die Taste, solange gehalten";
      const press = (d) => send({ midi_key: { key, down: d } });
      tryIt.addEventListener("pointerdown", (ev) => { tryIt.setPointerCapture(ev.pointerId); press(true); });
      ["pointerup", "pointercancel"].forEach(t => tryIt.addEventListener(t, () => press(false)));
      const del = el("button", "danger", "Entfernen");
      del.addEventListener("click", () => remove(key));
      bar.append(tryIt, del);
    }
    form.append(bar, msg);
  }
  const remove = async (key) => { dirty = false; await api("DELETE", "/api/midi/map/" + key); };

  function buildList() {
    list.textContent = "";
    const keys = Object.keys(map).sort((a, b) => a.split(":")[0].localeCompare(b.split(":")[0]) || a.split(":")[1] - b.split(":")[1]);
    list.append(el("h3", "", "Belegte Tasten"));
    if (!keys.length) list.append(el("p", "shint", "Noch keine. Die Belegung wird mit der Show gespeichert."));
    keys.forEach(key => {
      const b = map[key], row = el("button", "mrow");
      const dot = el("i"); dot.style.background = COLOR[b.kind];
      row.append(dot, el("b", "", keyName(key)), el("span", "", bindingText(b)), el("small", "", KIND[b.kind]));
      row.addEventListener("click", () => select(key));
      list.append(row);
    });
  }

  // ---------------------------------------------------------------- Fenster
  function build() {
    page.textContent = "";
    const head = el("div", "stitle mhead");
    badge = el("span", "sbadge");
    const l = el("label", "stoggle"); enabled = el("input"); enabled.type = "checkbox"; enabled.disabled = true;
    l.append(enabled, el("span", "", "MIDI-Eingang"));
    deviceSelect = el("select"); deviceSelect.setAttribute("aria-label", "MIDI-Gerät"); deviceSelect.disabled = true;
    const scan = el("button", "", "Neu suchen"); scan.addEventListener("click", loadDevices);
    const x = el("button", "mclose", "Schließen"); x.addEventListener("click", close);
    head.append(el("h2", "", "MIDI-Mapping"), l, deviceSelect, scan, badge, x);
    [enabled, deviceSelect].forEach(i => i.addEventListener("change", async () => {
      fillDevices(await api("PUT", "/api/midi", { enabled: enabled.checked, device: deviceSelect.value }));
    }));
    picture = el("div", "mpic");
    octaveText = el("span"); signal = el("span");
    const info = el("div", "minfo"); info.append(octaveText, signal);
    const cols = el("div", "mcols"); form = el("section", "scard mform"); list = el("section", "scard mlist");
    cols.append(form, list);
    page.append(head, picture, info, cols);
    draw(); buildForm(); buildList(); renderStatus(); loadDevices();
  }
  function fillDevices(d) {
    if (!d.ok) return;
    const opts = [["auto", "Automatisch (AKAI LPK25)"], ...d.devices.map(n => [n, n])];
    if (!opts.some(o => o[0] === d.device)) opts.push([d.device, d.device + " (nicht gefunden)"]);
    deviceSelect.replaceChildren(...selectInput(opts).children);
    deviceSelect.value = d.device; enabled.checked = d.enabled;
    deviceSelect.disabled = enabled.disabled = false;
  }
  async function loadDevices() { try { fillDevices(await api("GET", "/api/midi")); } catch (e) { /* Verbindung fehlt, steht oben */ } }
  function renderStatus() {
    $("midibtn").classList.toggle("ok", !!status && status.ok);
    $("midibtn").title = "Tasten eines MIDI-Keyboards belegen\n" + (status ? status.text : "MIDI-Eingang ist aus");
    if (!badge) return;
    badge.textContent = status ? (status.ok ? "verbunden: " + status.text : status.text) : "aus";
    badge.className = "sbadge " + (status ? (status.ok ? "ok" : "err") : "");
  }
  function close() { page.classList.add("hidden"); $("midibtn").focus(); }
  $("midibtn").addEventListener("click", () => {
    if (isOpen()) { close(); return; }
    dirty = false; page.classList.remove("hidden"); build();
  });
  page.addEventListener("keydown", (ev) => { if (ev.key === "Escape") close(); });

  // Nachrichten vom Server, weitergereicht von app.js
  window.addEventListener("kl-midi", (ev) => {
    const m = ev.detail;
    if (m.type === "midi") { status = m.midi; renderStatus(); }
    else if (m.type === "ui") {
      map = m.ui.midi || {};
      if (isOpen()) { draw(); buildList(); if (!dirty) buildForm(); }
    } else if (m.type === "midi_key") {
      if (m.down) down.add(m.key); else down.delete(m.key);
      if (!isOpen()) return;
      if (m.down) {
        signal.textContent = `Zuletzt gedrückt: ${keyName(m.key)} (${m.key.replace("note:", "Note ").replace("cc:", "CC ")})`;
        // eine angefangene Eingabe nicht durch Spielen am Keyboard verwerfen
        if (m.key !== selected && !dirty) select(m.key); else showKey(m.key);
      }
      mark();
    }
  });
})();
