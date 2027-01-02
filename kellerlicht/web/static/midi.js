"use strict";
// MIDI-Fenster: gezeichnetes AKAI LPK25 und die Midicraft-Pulte. Element anklicken oder am Gerät benutzen,
// dann eine Funktion zuweisen.

(() => {
  const page = $("midi");
  const KINDS = ["executor", "sequence", "macro", "group", "preset", "overwrite", "speed", "command"];
  const KIND = Object.assign({}, KIND_NAMES, { executor: "Executor", sequence: "Sequenz", overwrite: "Preset überschreiben", grandmaster: "Grandmaster", speed: "Tempo (Speed Master)" });
  const VALUE_KINDS = ["executor", "sequence", "group", "grandmaster", "speed"];      // Fader, Potis und Encoder
  const VALUE_FN = { master: "Helligkeit", start: "Helligkeit mit Start" };
  const kindName = (kind, isReg) => kind === "speed" && !isReg ? "Tempo eintippen (Tap)" : KIND[kind];
  const PART = { b: "Taste", f: "Fader", p: "Poti", e: "Encoder" };
  const hasFunction = (kind) => kind === "executor" || kind === "sequence";
  const COLOR = { executor: "#ffb400", sequence: "#6cf06c", macro: "#ff6b6b", group: "#5aa9ff", preset: "#3fd6c0", overwrite: "#3fd6c0", command: "#c58bff", grandmaster: "#f2f2f2", speed: "#ff8ad8" };
  const NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const KEYS = 25, LOWEST = 48;           // Grundstellung des LPK25: C3 bis C5
  const SUSTAIN = "cc:64";
  // Aufdruck über den Tasten (Zweitfunktionen des Geräts), hilft beim Wiederfinden
  const PRINT = ["1/4", "1/4T", "1/8", "1/8T", "1/16", "1/16T", "1/32", "1/32T", "", "UP", "DOWN", "INCL", "EXCL",
                 "ORDER", "RAND", "", "OCT 0", "OCT 1", "OCT 2", "OCT 3", "", "PROG1", "PROG2", "PROG3", "PROG4"];

  let status = null, map = {}, octave = 0, selected = null, dirty = false;
  let view = "lpk", models = {}, devices = [], pulte = {}, learn = null, values = {};    // view: lpk oder Pult
  let copied = null, undo = null;         // kopierte Belegung {key, b}; was beim Einfügen ersetzt wurde {key, b}
  let copyForm = () => {};                // kopiert, was gerade im Formular steht
  const down = new Set();
  let picture, form, list, badge, deviceSelect, enabled, octaveText, signal, tabs, head, setup, body;

  const isOpen = () => !page.classList.contains("hidden");
  const noteName = (n) => NOTES[n % 12] + (Math.floor(n / 12) - 1);
  const pultOf = (key) => key.indexOf("/") > 0 ? key.split("/")[0] : "lpk";
  const isValue = (key) => pultOf(key) !== "lpk" && key.split("/")[1][0] !== "b";
  const keyName = (key) => {
    if (pultOf(key) !== "lpk") { const e = key.split("/")[1]; return PART[e[0]] + " " + e.slice(1); }
    const [kind, n] = key.split(":");
    return key === SUSTAIN ? "Sustain" : kind === "note" ? noteName(+n) : "Regler " + n;
  };
  const MAX_ACTIONS = 20;
  const moreOf = (b) => b.more || [];
  function bindingText(b) {
    if (b.label) return b.label;
    return actionText(b) + (moreOf(b).length ? " +" + moreOf(b).length : "");
  }
  function actionText(b) {
    if (b.kind === "grandmaster") return "Grandmaster";
    if (b.kind === "overwrite") return elementText({ kind: "preset", ref: b.source });
    if (VALUE_FN[b.function]) return elementText({ kind: b.kind, ref: b.ref });
    if (b.kind === "speed") return "Tap " + elementText({ kind: b.kind, ref: b.ref });
    // Name nur von der aktuellen Seite: der Executor gilt immer dort
    const s = b.function === "goto" && b.kind === "sequence" ? seqOf(b.ref) : null, cue = s && s.cues.find(c => String(c.number) === b.cue);
    if (cue && cue.label) return cue.label;       // mehrere Tasten derselben Sequenz heißen wie ihre Cue
    if (hasFunction(b.kind)) return `${elementText({ kind: b.kind, ref: b.ref })} ${b.function === "goto" ? "Cue " + b.cue : FN_NAMES[b.function]}`;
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
    node.append(svg("title", {}, keyName(key) + ": " + (b ? [b].concat(moreOf(b)).map(a => kindName(a.kind, isValue(key)) + " " + actionText(a)).join(", dann ") : "frei")));
    node.addEventListener("click", () => select(key));
    node.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(key); const n = picture.querySelector(`[data-key="${key}"]`); if (n) n.focus(); }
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

  // Text auf höchstens n Zeilen zu je w Zeichen verteilen
  function lines(text, w, n) {
    const out = [""];
    text.split(/\s+/).forEach(word => {
      const last = out[out.length - 1];
      if (!last) out[out.length - 1] = word;
      else if ((last + " " + word).length <= w) out[out.length - 1] = last + " " + word;
      else out.push(word);
    });
    if (out.length > n) out.splice(n - 1, out.length, out.slice(n - 1).join(" "));
    return out.map(l => cut(l, w));
  }

  // Neutrale Zeichnung im Hochformat: fünf Spalten, oben Anzeige und Menü-Encoder
  const ROW = { b: 84, f: 330, p: 118, e: 118 }, CASE_H = 1000, TOP = 130, FADER = 232;
  function drawPart(key, type, x, y) {
    const b = map[key], cx = x + 42, g = pressable(svg("g", { class: "part " + type }), key);
    if (b) g.classList.add("used");
    const color = b ? COLOR[b.kind] : "#8a8a93";
    g.append(svg("rect", { class: "hit", x, y, width: 84, height: ROW[type], fill: "transparent" }));
    if (type === "b") {
      g.append(svg("rect", { class: "body", x: x + 2, y: y + 2, width: 80, height: 76, rx: 10 }),
               svg("rect", { class: "led", x: x + 7, y: y + 6, width: 70, height: 62, rx: 8, fill: color }));
      const t = b ? lines(bindingText(b), 9, 3) : [key.split("/b")[1]];
      t.forEach((l, i) => g.append(svg("text", { class: b ? "pfunc" : "pnum", x: cx, y: y + 42 + (i - (t.length - 1) / 2) * 17 }, l)));
    } else if (type === "f") {
      for (let i = 0; i <= 10; i++) g.append(svg("path", { class: "scale", d: `M${x + 12} ${y + 22 + i * FADER / 10} h34` }));
      g.append(svg("rect", { class: "slot", x: x + 24, y: y + 10, width: 10, height: FADER + 24, rx: 5 }),
               svg("rect", { class: "body cap", x: x + 9, y: y + 4, width: 40, height: 36, rx: 4 }),
               svg("path", { class: "capline", d: `M${x + 9} ${y + 22} h40`, stroke: color }));
      if (b) g.append(svg("text", { class: "pside", x: x + 66, y: y + 264, transform: `rotate(-90 ${x + 66} ${y + 264})`, dy: ".35em" },
                          cut(bindingText(b), 25)));
      else g.append(svg("text", { class: "pnum", x: x + 64, y: y + 264 }, key.split("/")[1].slice(1)));
      g.append(svg("text", { class: "pval", x: x + 29, y: y + 296 }));
    } else {
      g.append(svg("circle", { class: "ring", cx, cy: y + 42, r: 33 }), svg("circle", { class: "body", cx, cy: y + 42, r: 26 }),
               svg("path", { class: "hand", d: `M${cx} ${y + 36} v-18`, stroke: color }),
               svg("text", { class: "plabel", x: cx, y: y + 94 }, b ? cut(bindingText(b), 11) : key.split("/")[1].slice(1)));
      g.append(svg("text", { class: "pval", x: cx, y: y + 111 }));
    }
    g.dataset.x = x; g.dataset.y = y;
    return g;
  }
  function placeValue(key) {
    const g = picture && picture.querySelector(`[data-key="${key}"]`), v = values[key];
    if (!g || !isValue(key)) return;
    const part = v === undefined ? 0 : v / 127, type = key.split("/")[1][0], b = map[key];
    g.querySelector(".pval").textContent = v === undefined ? "" : b && b.kind === "speed" ? Math.round(b.low + (b.high - b.low) * part) + " BPM" : Math.round(part * 100) + " %";
    if (type === "f") {
      const move = `translate(0 ${(1 - part) * FADER})`;
      g.querySelector(".cap").setAttribute("transform", move); g.querySelector(".capline").setAttribute("transform", move);
    } else g.querySelector(".hand").setAttribute("transform", `rotate(${-135 + part * 270} ${+g.dataset.x + 42} ${+g.dataset.y + 42})`);
  }
  function drawPult() {
    const m = models[view], name = view.toUpperCase();
    if (!m) { picture.textContent = ""; return; }
    const s = svg("svg", { viewBox: `0 0 500 ${CASE_H}`, class: "pult", role: "group", "aria-label": "Midicraft " + name });
    s.append(svg("rect", { class: "case", x: 2, y: 2, width: 496, height: CASE_H - 4, rx: 30 }),
             svg("text", { class: "model", x: 38, y: 80 }, name),
             svg("rect", { class: "screen", x: 300, y: 42, width: 84, height: 48, rx: 4 }),
             svg("text", { class: "stext", x: 342, y: 71 }, pulte[view] && pulte[view].channel ? "Kanal " + pulte[view].channel : "Menü"),
             svg("circle", { class: "menu", cx: 428, cy: 66, r: 24 }));
    const used = m.rows.reduce((a, t) => a + ROW[t], 0), gap = Math.min(70, (CASE_H - TOP - 30 - used) / (m.rows.length - 1));
    let y = TOP + (CASE_H - TOP - 30 - used - gap * (m.rows.length - 1)) / 2;
    const count = { b: 0, f: 0, p: 0, e: 0 };
    m.rows.forEach(type => {
      for (let i = 0; i < 5; i++) s.append(drawPart(`${view}/${type}${++count[type]}`, type, 40 + i * 84, y));
      y += ROW[type] + gap;
    });
    picture.replaceChildren(s);
    picture.querySelectorAll(".part:not(.b)").forEach(g => placeValue(g.dataset.key));
    octaveText.textContent = ""; mark();
  }

  function draw() {
    if (view !== "lpk") { drawPult(); return; }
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
      n.classList.toggle("learn", !!learn && n.dataset.key === learn.pult + "/" + learn.element);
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
  function select(key) {
    if (pultOf(key) !== view) show(pultOf(key));
    selected = key; dirty = false; showKey(key); mark(); buildForm();
  }

  const cuesOf = (kind, ref) => {
    const x = kind === "executor" ? execOf(ref) : null, s = seqOf(x ? x.sequence : kind === "sequence" ? ref : "");
    return s ? s.cues.map(c => [String(c.number), `${c.number} ${c.label || ""}`]) : [];
  };
  // Felder für eine einzelne Funktion. read() liefert sie für den Server, error() sagt, was noch fehlt.
  function actionFields(start, isReg) {
    const node = el("div", "mref"), kind = field(node, "Funktion", selectInput((isReg ? VALUE_KINDS : KINDS).map(k => [k, kindName(k, isReg)]), start.kind));
    const box = el("div", "mref"); node.append(box);
    let ref = () => "", fn = () => "go", range = () => ({});
    const buildRef = () => {
      box.textContent = ""; fn = () => isReg ? "master" : "go"; range = () => ({});
      const same = kind.value === start.kind;
      if (kind.value === "command") {
        const i = field(box, "Befehl", textInput(same ? start.ref : "", "z. B. Fixture 1 Thru 8 At Full"));
        ref = () => i.value.trim();
        return;
      }
      if (kind.value === "grandmaster") { box.append(el("small", "", "Regelt die Helligkeit von allem.")); ref = () => ""; return; }
      if (kind.value === "overwrite") {
        const from = field(box, "Dieses Preset", selectInput(sourceOptions(same ? start.source : ""), same ? start.source : ""));
        const toBox = el("div", "mref"); let to = null;
        const buildTo = () => {
          const old = to ? to.value : same ? start.ref : "", cur = canOverwrite(from.value, old) ? old : "";
          toBox.textContent = "";
          to = from.value ? field(toBox, "überschreibt dieses Preset", selectInput(targetOptions(from.value, cur), cur)) : null;
        };
        from.addEventListener("change", buildTo); buildTo();
        ref = () => to ? to.value : ""; range = () => ({ source: from.value });
        box.append(toBox, el("small", "", OVERWRITE_HELP));
        return;
      }
      const opts = refOptions(kind.value);
      if (same && start.ref && !opts.some(o => o[0] === start.ref)) opts.push([start.ref, start.ref + " (gibt es nicht)"]);
      if (!opts.length) { box.append(el("p", "shint", "Davon gibt es in der Show noch nichts.")); ref = () => ""; return; }
      const s = field(box, "Objekt", selectInput(opts, same && start.ref ? start.ref : opts[0][0]));
      ref = () => s.value;
      if (kind.value === "speed") {
        if (!same) s.value = mainSpeed();
        if (!isReg) {
          box.append(el("small", "", "Im Takt der Musik drücken, ab dem zweiten Mal gilt das Tempo. Es wirkt auf alle Sequenzen mit diesem Speed Master."));
          return;
        }
        const two = el("div", "two"); box.append(two);
        const low = field(two, "Ganz unten (BPM)", numInput(same ? start.low : 0, 0, 600)), high = field(two, "Ganz oben (BPM)", numInput(same ? start.high : 225, 0, 600));
        range = () => ({ low: +low.value, high: +high.value });
        box.append(el("small", "", "Wirkt auf alle Sequenzen mit diesem Speed Master. Ein Regler hat 128 Stufen: Ist der Bereich höchstens 127 BPM groß, trifft er jedes ganze Tempo."));
        return;
      }
      if (isReg) {
        if (!hasFunction(kind.value)) { box.append(el("small", "", "Begrenzt die Helligkeit aller Fixtures der Gruppe.")); return; }
        const f = field(box, "Regelt", selectInput(Object.keys(VALUE_FN).map(x => [x, VALUE_FN[x]]), same ? start.function : "master"));
        fn = () => f.value;
        box.append(el("small", "", "Mit Start: Aufziehen schaltet die Sequenz ein, bei 0 geht sie aus."
          + (kind.value === "executor" ? " Es gilt immer die aktuelle Seite." : "")));
      } else if (hasFunction(kind.value)) {
        const f = field(box, "Beim Drücken", selectInput(ui.exec_functions.concat("goto").map(x => [x, FN_NAMES[x]]), same ? start.function : "go"));
        fn = () => f.value;
        const cueBox = el("div", "mref"), buildCue = () => {
          cueBox.textContent = ""; range = () => ({});
          if (f.value !== "goto") return;
          const opts = cuesOf(kind.value, s.value), old = same && s.value === start.ref ? start.cue : "";
          if (old && !opts.some(o => o[0] === old)) opts.push([old, `Cue ${old} (gibt es nicht)`]);
          if (!opts.length) { cueBox.append(el("p", "shint", "Hier gibt es noch keine Cue.")); return; }
          const c = field(cueBox, "Cue", selectInput(opts, old || opts[0][0]));
          range = () => ({ cue: c.value });
        };
        box.append(cueBox);
        [s, f].forEach(i => i.addEventListener("change", buildCue)); buildCue();
        box.append(el("small", "", "Goto Cue: startet immer diese Cue. Temp: an, solange gedrückt. Flash: voll, solange gedrückt. Swap: wie Flash, alle anderen dunkel."
          + (kind.value === "executor" ? " Es gilt immer die aktuelle Seite." : "")));
      }
    };
    kind.addEventListener("change", buildRef); buildRef();
    return {
      node,
      error: () => ref() || kind.value === "grandmaster" ? "" : kind.value === "command" ? "Bitte einen Befehl eingeben." : kind.value === "overwrite" ? "Bitte beide Presets wählen." : "Bitte ein Objekt wählen.",
      read: () => Object.assign({ kind: kind.value, ref: ref(), function: fn() }, range()),
    };
  }

  // ---------------------------------------------------------------- Kopieren
  const fullName = (key) => keyName(key) + " (" + (pultOf(key) === "lpk" ? "LPK25" : pultOf(key).toUpperCase()) + ")";
  async function store(key, b) {          // b = null: Belegung entfernen. Liefert den Fehlertext
    try {
      const j = await api(b ? "PUT" : "DELETE", "/api/midi/map/" + key, b || undefined);
      return j.ok ? "" : j.msg || "Speichern fehlgeschlagen";
    } catch (e) { return "Keine Verbindung zu KellerLicht"; }
  }
  const canPaste = () => !!copied && !!selected && selected !== copied.key && isValue(selected) === isValue(copied.key);
  async function paste() {
    if (!canPaste()) return;
    const key = selected, old = map[key] || null, error = await store(key, copied.b);
    if (!error) { undo = { key, b: old }; dirty = false; }
    buildForm();
    if (error) form.querySelector(".mclip .err").textContent = error;
  }
  function clipRow() {
    if (!copied) return;
    const box = el("div", "mclip"), bar = el("div", "row"), put = el("button", "go", "Einfügen"), end = el("button", "", "Verwerfen");
    box.append(el("span", "", `Kopiert: ${fullName(copied.key)}, ${bindingText(copied.b)}`));
    put.disabled = !canPaste(); put.addEventListener("click", paste);
    end.title = "Kopie vergessen"; end.addEventListener("click", () => { copied = undo = null; clipRowAgain(); });
    bar.append(put);
    if (undo && undo.key === selected) {
      const back = el("button", "", "Rückgängig");
      back.title = undo.b ? "Vorherige Belegung wiederherstellen" : "Eingefügte Belegung wieder entfernen";
      back.addEventListener("click", async () => {
        const error = await store(undo.key, undo.b);
        if (!error) { undo = null; dirty = false; }
        buildForm();
        if (error) form.querySelector(".mclip .err").textContent = error;
      });
      bar.append(back);
    }
    bar.append(end);
    const hint = !selected || selected === copied.key ? "Jetzt das Ziel anklicken oder am Gerät benutzen, auch auf einem anderen Gerät."
      : isValue(selected) !== isValue(copied.key) ? "Tasten lassen sich nur auf Tasten kopieren, Regler nur auf Regler."
      : undo && undo.key === selected ? "Eingefügt. Weitere Ziele sind möglich." : map[selected] ? "Ersetzt die bisherige Belegung." : "";
    if (hint) box.append(el("small", "", hint));
    const err = el("div", "smsg err"); err.setAttribute("role", "status");
    box.append(bar, err); form.insertBefore(box, form.firstChild);
  }
  function clipRowAgain() {               // ohne eine angefangene Eingabe zu verwerfen
    const old = form.querySelector(".mclip");
    if (old) old.remove();
    clipRow();
  }

  function buildForm() {
    form.textContent = ""; copyForm = () => {};
    fillForm(); clipRow();
  }
  function fillForm() {
    if (!selected) {
      form.append(el("h3", "", "Taste belegen"),
                  el("p", "shint", view === "lpk" ? "Taste im Bild anklicken oder am Keyboard drücken."
                    : "Taste oder Regler im Bild anklicken oder am Pult benutzen."));
      return;
    }
    const key = selected, cur = map[key], isReg = isValue(key),
      start = cur || { kind: "executor", ref: "", function: isReg ? "master" : "go", label: "" };
    form.append(el("h3", "", view === "lpk" ? `Taste ${keyName(key)}` : keyName(key)));
    const steps = el("div", "msteps"); form.append(steps);
    let actions = [start].concat(moreOf(start)).map(x => actionFields(x, isReg));
    const number = () => {
      steps.textContent = "";
      actions.forEach((a, i) => {
        if (actions.length > 1) {
          const top = el("div", "mstep"), x = el("button", "", "Entfernen");
          x.setAttribute("aria-label", `${i + 1}. Funktion entfernen`);
          x.addEventListener("click", () => { actions = actions.filter(o => o !== a); dirty = true; number(); });
          top.append(el("b", "", `${i + 1}. Funktion`), x); steps.append(top);
        }
        steps.append(a.node);
      });
      more.disabled = actions.length >= MAX_ACTIONS;
    };
    const more = el("button", "madd", "+ Weitere Funktion");
    more.title = isReg ? "Der Regler steuert dann mehrere Dinge zugleich" : "Die Taste löst dann alles der Reihe nach aus";
    more.addEventListener("click", () => {
      actions.push(actionFields({ kind: isReg ? "executor" : "command", ref: "", function: isReg ? "master" : "go" }, isReg));
      dirty = true; number();
      actions[actions.length - 1].node.querySelector("select").focus();
    });
    number(); form.append(more);
    const label = field(form, "Beschriftung (leer = automatisch)", textInput(start.label));
    form.oninput = () => { dirty = true; };

    const msg = el("div", "smsg err"); msg.setAttribute("role", "status");
    const bar = el("div", "row"), ok = el("button", "go", "Zuweisen");
    const collect = () => {               // null, wenn noch etwas fehlt
      const missing = actions.map(a => a.error()), bad = missing.findIndex(t => t);
      msg.textContent = bad < 0 ? "" : (actions.length > 1 ? `${bad + 1}. Funktion: ` : "") + missing[bad];
      const all = bad < 0 ? actions.map(a => a.read()) : null;
      return all && Object.assign(all[0], { label: label.value.trim(), more: all.slice(1) });
    };
    ok.addEventListener("click", async () => {
      const b = collect();
      if (!b) return;
      ok.disabled = true;
      const error = await store(key, b);
      ok.disabled = false;
      if (error) { msg.textContent = error; return; }
      if (undo && undo.key === key) undo = null;
      dirty = false; if (selected === key) buildForm();
    });
    bar.append(ok);
    if (cur) {
      const copy = el("button", "", "Kopieren");
      copy.title = "Alle Funktionen und die Beschriftung kopieren (Strg+C), dann auf einer anderen Taste einfügen (Strg+V)";
      copyForm = () => { const b = collect(); if (b) { copied = { key, b }; undo = null; clipRowAgain(); } };
      copy.addEventListener("click", () => copyForm());
      bar.append(copy);
    }
    if (cur && isReg) {
      const del = el("button", "danger", "Entfernen");
      del.addEventListener("click", () => remove(key));
      bar.append(del);
    } else if (cur) {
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
    const p = pulte[view];
    if (!p) return;
    const el0 = key.split("/")[1], sig = p.signals[el0], row = el("div", "row msig");
    const teach = el("button", "", "Anlernen"); teach.disabled = !p.enabled;
    teach.title = p.enabled ? "Danach dieses Bedienelement am Pult benutzen" : "Zuerst „Angeschlossen“ einschalten";
    teach.addEventListener("click", () => startLearn(el0));
    row.append(el("span", "", "Signal: " + (sig ? sig.replace("note:", "Note ").replace("cc:", "CC ") : "noch nicht angelernt")), teach);
    form.append(row);
  }
  const remove = async (key) => { dirty = false; await api("DELETE", "/api/midi/map/" + key); };

  function buildList() {
    list.textContent = "";
    const part = (k) => /^(.*?)(\d+)$/.exec(k);
    const keys = Object.keys(map).filter(k => pultOf(k) === view)
      .sort((a, b) => part(a)[1].localeCompare(part(b)[1]) || part(a)[2] - part(b)[2]);
    list.append(el("h3", "", view === "lpk" ? "Belegte Tasten" : "Belegung"));
    if (!keys.length) list.append(el("p", "shint", "Noch keine. Die Belegung wird mit der Show gespeichert."));
    keys.forEach(key => {
      const b = map[key], row = el("button", "mrow");
      const dot = el("i"); dot.style.background = COLOR[b.kind];
      row.append(dot, el("b", "", keyName(key)), el("span", "", bindingText(b)), el("small", "", moreOf(b).length ? `${moreOf(b).length + 1} Funktionen` : b.kind === "speed" && !isValue(key) ? "Tempo eintippen" : b.kind === "speed" ? `Tempo · ${b.low} bis ${b.high} BPM` : VALUE_FN[b.function] && b.kind !== "grandmaster" ? KIND[b.kind] + " · " + VALUE_FN[b.function] : KIND[b.kind]));
      row.addEventListener("click", () => select(key));
      list.append(row);
    });
  }

  // ---------------------------------------------------------------- Pult einrichten
  const pultApi = async (method, path, data) => {
    try { const j = await api(method, "/api/midi/" + path, data); return j.ok ? "" : j.msg || "Fehlgeschlagen"; }
    catch (e) { return "Keine Verbindung zu KellerLicht"; }
  };
  async function startLearn(what) {
    const error = await pultApi("POST", `pult/${view}/learn`, { what });
    if (error) setup.querySelector(".smsg").textContent = error;
  }
  function buildSetup() {
    setup.textContent = "";
    const p = pulte[view], m = models[view];
    if (view === "lpk" || !p || !m) return;
    const row = el("div", "msetrow"), msg = el("div", "smsg err"); msg.setAttribute("role", "status");
    const check = (text, on) => {
      const l = el("label", "stoggle"), i = el("input"); i.type = "checkbox"; i.checked = on;
      l.append(i, el("span", "", text)); row.append(l); return i;
    };
    const on = check("Angeschlossen", p.enabled);
    const opts = [["auto", "Automatisch (Midicraft)"], ...devices.map(n => [n, n])];
    if (!opts.some(o => o[0] === p.device)) opts.push([p.device, p.device + " (nicht gefunden)"]);
    const device = selectInput(opts, p.device); device.setAttribute("aria-label", "MIDI-Gerät");
    const channels = [["0", "Jeder Kanal"]];
    for (let i = 1; i <= 16; i++) channels.push([String(i), "Kanal " + i]);
    const channel = selectInput(channels, String(p.channel)); channel.setAttribute("aria-label", "MIDI-Kanal");
    row.append(device, channel);
    const leds = check("LEDs", p.leds); leds.parentNode.title = "Tasten leuchten am Pult in der Farbe ihrer Funktion, hell wenn aktiv";
    [on, device, channel, leds].forEach(i => i.addEventListener("change", async () => {
      msg.textContent = await pultApi("PUT", "pult/" + view, { enabled: on.checked, device: device.value, channel: +channel.value, leds: leds.checked });
    }));
    const button = (text, title, run) => {
      const b = el("button", "", text); b.title = title; b.disabled = !p.enabled; b.addEventListener("click", run); row.append(b);
    };
    if (m.setup) button("Einrichten", "Eine Taste am Pult drücken: erkennt Kanal und Notenbereich", () => startLearn("setup"));
    button("Alle anlernen", "Alle Tasten und Regler der Reihe nach am Pult benutzen", () => startLearn("all"));
    if (Object.keys(p.map).length || p.offset) {
      button("Zurücksetzen", "Angelernte Signale vergessen", async () => { msg.textContent = await pultApi("DELETE", `pult/${view}/signals`); });
    }
    setup.append(row);
    if (learn && learn.pult === view) {
      const box = el("div", "mlearn"), name = keyName(view + "/" + learn.element);
      box.setAttribute("role", "status");
      box.append(el("b", "", (learn.element[0] === "b" ? "Jetzt am Pult drücken: " : "Jetzt am Pult bewegen: ") + name),
                 el("span", "", "Im Bild hervorgehoben." + (learn.left > 1 ? ` Noch ${learn.left}.` : "") + (learn.text ? " " + learn.text : "")));
      const stop = el("button", "", "Abbrechen"); stop.addEventListener("click", () => pultApi("DELETE", "learn"));
      box.append(stop); setup.append(box);
    } else if (p.enabled && !Object.keys(p.signals).length) {
      setup.append(el("p", "shint", "Für dieses Pult ist keine Werksbelegung bekannt. Bitte einmal „Alle anlernen“."
        + (m.rows.indexOf("e") >= 0 ? " Die Encoder dafür am Pult auf absolute Werte stellen." : "")));
    }
    if (p.warn) setup.append(el("p", "mwarn", p.warn));
    setup.append(msg);
  }

  // ---------------------------------------------------------------- Fenster
  function show(v) {
    view = v; selected = null; dirty = false;
    page.classList.toggle("pultview", v !== "lpk");
    buildTabs(); buildSetup(); draw(); buildForm(); buildList(); renderStatus();
  }
  function buildTabs() {
    tabs.textContent = "";
    ["lpk", ...Object.keys(models)].forEach(v => {
      const s = v === "lpk" ? status : pulte[v] && pulte[v].enabled ? pulte[v] : null;
      const b = el("button", (v === view ? "cur" : "") + (s ? (s.ok ? " ok" : v === "lpk" && deviceSelect.value === "auto" ? "" : " err") : ""), v === "lpk" ? "LPK25" : v.toUpperCase());
      b.setAttribute("aria-pressed", String(v === view));
      b.addEventListener("click", () => show(v)); tabs.append(b);
    });
  }
  function build() {
    page.textContent = "";
    const top = el("div", "stitle mhead");
    badge = el("span", "sbadge");
    head = el("span", "mkbd");
    const l = el("label", "stoggle"); enabled = el("input"); enabled.type = "checkbox"; enabled.disabled = true;
    l.append(enabled, el("span", "", "MIDI-Eingang"));
    deviceSelect = el("select"); deviceSelect.setAttribute("aria-label", "MIDI-Gerät"); deviceSelect.disabled = true;
    head.append(l, deviceSelect);
    const scan = el("button", "", "Neu suchen"); scan.addEventListener("click", loadDevices);
    const x = el("button", "mclose", "Schließen"); x.addEventListener("click", close);
    top.append(el("h2", "", "MIDI-Mapping"), head, scan, badge, x);
    [enabled, deviceSelect].forEach(i => i.addEventListener("change", async () => {
      fillDevices(await api("PUT", "/api/midi", { enabled: enabled.checked, device: deviceSelect.value }));
    }));
    tabs = el("div", "mtabs"); setup = el("div", "msetup"); body = el("div", "mbody");
    picture = el("div", "mpic");
    octaveText = el("span"); signal = el("span");
    const info = el("div", "minfo"); info.append(octaveText, signal);
    const left = el("div", "mleft"); left.append(picture, info);
    const cols = el("div", "mcols"); form = el("section", "scard mform"); list = el("section", "scard mlist");
    cols.append(form, list);
    body.append(left, cols);
    page.append(top, tabs, setup, body);
    show(view); loadDevices();
  }
  function fillDevices(d) {
    if (!d.ok) return;
    const fresh = !Object.keys(models).length;
    models = d.models; devices = d.devices; values = d.values;
    const opts = [["auto", "Automatisch (AKAI LPK25)"], ...d.devices.map(n => [n, n])];
    if (!opts.some(o => o[0] === d.device)) opts.push([d.device, d.device + " (nicht gefunden)"]);
    deviceSelect.replaceChildren(...selectInput(opts).children);
    deviceSelect.value = d.device; enabled.checked = d.enabled;
    deviceSelect.disabled = enabled.disabled = false;
    buildTabs(); buildSetup();
    if (fresh || view !== "lpk") draw();
  }
  async function loadDevices() { try { fillDevices(await api("GET", "/api/midi")); } catch (e) { /* Verbindung fehlt, steht oben */ } }
  function renderStatus() {
    const active = Object.keys(pulte).filter(v => pulte[v].enabled);
    $("midibtn").classList.toggle("ok", !!status && status.ok || active.some(v => pulte[v].ok));
    $("midibtn").title = "Tasten eines MIDI-Keyboards oder Pults belegen\n" + (status ? status.text : "MIDI-Eingang ist aus")
      + active.map(v => "\n" + v.toUpperCase() + ": " + pulte[v].text).join("");
    if (!badge) return;
    const s = view === "lpk" ? status : pulte[view] && pulte[view].enabled ? pulte[view] : null;
    badge.textContent = s ? (s.ok ? "verbunden: " + s.text : s.text) : "aus";
    badge.className = "sbadge " + (s ? (s.ok ? "ok" : "err") : "");
  }
  function close() { page.classList.add("hidden"); $("midibtn").focus(); }
  $("midibtn").addEventListener("click", () => {
    if (isOpen()) { close(); return; }
    dirty = false; page.classList.remove("hidden"); build();
  });
  page.addEventListener("keydown", (ev) => { if (ev.key === "Escape") close(); });
  document.addEventListener("keydown", (ev) => {
    if (!isOpen() || !(ev.ctrlKey || ev.metaKey) || ev.shiftKey || ev.altKey || ev.repeat) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName) || String(window.getSelection())) return;    // Text kopieren wie gewohnt
    if (ev.key === "c") copyForm();
    else if (ev.key === "v" && canPaste()) { ev.preventDefault(); paste(); }
  });

  // Nachrichten vom Server, weitergereicht von app.js
  window.addEventListener("kl-midi", (ev) => {
    const m = ev.detail;
    if (m.type === "midi") {
      const old = learn;
      status = m.midi; pulte = m.pulte; learn = m.learn; renderStatus();
      if (!isOpen() || !tabs) return;
      buildTabs(); buildSetup(); mark();
      if (view !== "lpk") { draw(); if (!dirty) buildForm(); }
      if (learn && !old) signal.textContent = "";
    } else if (m.type === "midi_signal") {
      if (isOpen()) signal.textContent = `Nicht zugeordnet: ${m.text}`;
    } else if (m.type === "midi_value") {
      values[m.key] = m.value;
      if (!isOpen()) return;
      if (m.key !== selected && !dirty && !learn) select(m.key);
      placeValue(m.key);
    }
    else if (m.type === "ui") {
      map = m.ui.midi || {};
      if (isOpen()) { draw(); buildList(); if (!dirty) buildForm(); }
    } else if (m.type === "midi_key") {
      if (m.down) down.add(m.key); else down.delete(m.key);
      if (!isOpen()) return;
      if (m.down) {
        signal.textContent = `Zuletzt gedrückt: ${keyName(m.key)}${pultOf(m.key) === "lpk" ? " (" + m.key.replace("note:", "Note ").replace("cc:", "CC ") + ")" : " am " + pultOf(m.key).toUpperCase()}`;
        // eine angefangene Eingabe nicht durch Spielen am Keyboard verwerfen
        if (m.key !== selected && !dirty) select(m.key); else showKey(m.key);
      }
      mark();
    }
  });
})();
