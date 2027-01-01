"use strict";
// Fenster "Sequenzen": links alle mit Suche, rechts die gewählte zum Bearbeiten.
// Der Status kommt zehnmal je Sekunde, und eine Show kann hunderte Sequenzen haben. Zeilen bleiben deshalb
// stehen und werden nur angefasst, wenn sich an ihnen etwas ändert.

(() => {
  const FACTORS = [[0.125, "⅛"], [0.25, "¼"], [0.5, "½"], [1, "1"], [2, "2"], [4, "4"], [8, "8"], [16, "16"]];
  const FILTERS = [["all", "Alle"], ["running", "Laufen"], ["changed", "Geändert"]];
  // Farben fürs Licht: kräftiger als die der Kacheln
  const LIGHT = [["", "keine"], ["#ffffff", "Weiß"], ["#ffcc99", "Warmweiß"], ["#ff0000", "Rot"], ["#ff8000", "Orange"], ["#ffff00", "Gelb"],
                 ["#80ff00", "Hellgrün"], ["#00ff00", "Grün"], ["#00ffff", "Cyan"], ["#80c0ff", "Hellblau"], ["#0000ff", "Blau"],
                 ["#8000ff", "Violett"], ["#ff00ff", "Magenta"], ["#ff0080", "Pink"]];
  const EMPTY = { all: "Keine Sequenz gefunden.", running: "Gerade läuft keine davon.", changed: "Hier ist noch nichts geändert." };

  let words = [], filter = "all", selected = 0, data = null, loadedKey = "";
  const rows = new Map();       // Nummer -> { row, key, hidden }
  let wrap, list, count, edit, form = {}, numbers = "", scroll = 0;

  const num = (x) => String(Math.round(x * 1000) / 1000).replace(".", ",");
  const factorText = (f) => { const known = FACTORS.find(x => x[0] === f); return known ? known[1] : num(f); };
  const masterName = (n) => { const m = speedOf(n); return m ? speedText(m) : "Speed " + n; };
  const button = (text, title, action, cls) => {
    const b = el("button", cls || "", text);
    b.type = "button"; b.title = title;
    b.addEventListener("click", action);
    return b;
  };

  const colorName = (c) => { const known = LIGHT.find(x => x[0] === c); return known ? known[1] : c; };
  // Farbtasten und ein freies Feld. show(farbe) markiert die geltende.
  function palette(save) {
    const box = el("div", "swatches"), free = el("input");
    const keys = LIGHT.map(([c, name]) => {
      const b = button(c ? "" : "–", name, () => save(c));
      b.setAttribute("aria-label", name); b.style.background = c;
      return b;
    });
    free.type = "color"; free.title = "Andere Farbe"; free.setAttribute("aria-label", "Andere Farbe");
    if (free.type !== "color") free.placeholder = "#ff8800";          // iOS vor 12.2 zeigt dafür ein Textfeld
    free.addEventListener("change", () => save(free.value.trim()));
    box.append(...keys, free);
    const show = (color) => {
      const known = LIGHT.some(x => x[0] === color);
      keys.forEach((b, i) => b.classList.toggle("cur", LIGHT[i][0] === color));
      free.classList.toggle("cur", !known);
      if (document.activeElement !== free) free.value = color || (free.type === "color" ? "#000000" : "");
    };
    return { box, show };
  }

  // ---------------------------------------------------------------- Liste
  function build() {
    wrap = el("div", "seqs");
    const pane = el("div", "sqlist"), bar = el("div", "sqbar"), search = el("input", "sqsearch");
    search.type = "search"; search.placeholder = "Name oder Nummer suchen";
    search.setAttribute("aria-label", "Sequenz suchen");
    search.addEventListener("input", () => { words = search.value.toLowerCase().split(/\s+/).filter(Boolean); list.scrollTop = 0; syncList(); });
    bar.append(search);
    FILTERS.forEach(([name, text]) => {
      const b = button(text, "", () => {
        filter = name; list.scrollTop = 0;
        bar.querySelectorAll("button").forEach(x => x.classList.toggle("cur", x === b));
        syncList();
      }, name === filter ? "cur" : "");
      bar.append(b);
    });
    bar.append(count = el("span", "sqcount"));
    const head = el("div", "sqrow sqhead");
    [["no", "Nr."], ["name", "Name"], ["cue", "Cue"], ["tempo", "Speed Master"], ["prio", "Priorität"], ["keys", ""]]
      .forEach(([c, t]) => head.append(el("span", "sq" + c, t)));
    list = el("div", "sqrows");
    list.addEventListener("scroll", () => { scroll = list.scrollTop; });
    list.addEventListener("click", (ev) => {
      const row = ev.target.closest(".sqrow"), b = ev.target.closest("button[data-do]");
      if (!row) return;
      if (b) run(b.dataset.do + " Sequence " + row.dataset.n);
      else choose(+row.dataset.n);
    });
    pane.append(bar, head, list, el("p", "hint sqnone"));
    edit = el("div", "sqedit");
    wrap.append(pane, edit);
  }

  function makeRow(n) {
    const row = el("div", "sqrow");
    row.dataset.n = n;
    row.innerHTML = '<span class="sqno"></span><button type="button" class="sqname chip"></button><span class="sqcue"></span>' +
      '<span class="sqtempo"></span><span class="sqprio"></span>' +
      '<div class="sqkeys"><button type="button" data-do="Go" title="Nächste Cue">Go +</button>' +
      '<button type="button" data-do="Off" title="Sequenz ausschalten">Off</button></div>';
    row.querySelector(".sqno").textContent = n;
    return { row, key: "", hidden: false };
  }

  const title = (s) => s.label || "Seq " + s.number;
  function matches(s) {
    if (filter === "running" && s.current === null || filter === "changed" && !s.changed) return false;
    const text = (s.number + " " + s.label).toLowerCase();
    return words.every(w => text.includes(w));
  }

  function syncList() {
    const now = state.sequences.map(s => s.number).join();
    if (now !== numbers) {
      numbers = now;
      const wanted = new Set(state.sequences.map(s => s.number));
      rows.forEach((r, n) => { if (!wanted.has(n)) { r.row.remove(); rows.delete(n); } });
      state.sequences.forEach((s, i) => {
        if (!rows.has(s.number)) rows.set(s.number, makeRow(s.number));
        const row = rows.get(s.number).row;
        if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
      });
    }
    let shown = 0;
    state.sequences.forEach(s => {
      const r = rows.get(s.number), cue = s.cues.find(c => c.number === s.current);
      const cueText = cue ? "Cue " + cue.number + (cue.label ? " " + cue.label : "") : s.cues.length + (s.cues.length === 1 ? " Cue" : " Cues");
      const tempo = [s.speed_master ? masterName(s.speed_master) : "", s.speed_scale !== 1 ? "× " + factorText(s.speed_scale) : ""].filter(Boolean).join(" ");
      const key = [title(s), cueText, tempo, s.priority, !!cue, !!s.changed, s.number === selected, seqColor(s) || cueStripes(s)].join("\n");
      if (key !== r.key) {
        r.key = key;
        const set = (cls, text) => { const e = r.row.querySelector(cls); e.textContent = text; e.title = text; };
        set(".sqname", title(s)); set(".sqcue", cueText); set(".sqtempo", tempo);
        set(".sqprio", s.priority === "LTP" ? "" : s.priority);
        paint(r.row, seqColor(s) || cueStripes(s));
        r.row.classList.toggle("on", !!cue);
        r.row.classList.toggle("changed", !!s.changed);
        r.row.classList.toggle("cur", s.number === selected);
      }
      const hidden = !matches(s);
      if (hidden !== r.hidden) { r.hidden = hidden; r.row.classList.toggle("hidden", hidden); }
      if (!hidden) shown++;
    });
    const all = state.sequences.length;
    count.textContent = shown === all ? all + " Sequenzen" : shown + " von " + all;
    const none = wrap.querySelector(".sqnone");
    none.textContent = shown ? "" : all ? EMPTY[words.length ? "all" : filter] : 'Noch keine Sequenzen. Mit „Store Cue 1“ speichern oder aus grandMA3 übertragen.';
  }

  // ---------------------------------------------------------------- Bearbeiten
  function choose(n) {
    selected = n; data = null; loadedKey = "";
    wrap.classList.toggle("open", !!n);
    edit.textContent = ""; form = {};
    syncList(); syncEdit();
  }

  const request = (method, url, body) => api(method, url, body)
    .catch(() => ({ ok: false, msg: "Keine Verbindung zu KellerLicht. Bitte noch einmal versuchen." }));
  async function load() {
    const n = selected, r = await request("GET", "/api/sequences/" + n);
    if (n !== selected) return;
    if (r.ok) show(r); else setTimeout(() => { if (n === selected) loadedKey = ""; }, 1000);      // noch einmal versuchen
  }
  async function save(body) {
    const n = selected, r = await request("PUT", "/api/sequences/" + n, body);
    if (n !== selected) return;
    if (r.ok) show(r); else if (data) fill();
    form.error.textContent = r.ok ? "" : r.msg || "Die Änderung wurde nicht gespeichert.";
  }
  async function command(line) {
    const r = await request("POST", "/api/cmd", { cmd: line });
    if (r.ok && selected) load();
    else if (!r.ok) form.error.textContent = r.msg;
  }

  function show(r) {
    const rebuild = !data || data.cues.map(c => c.number).join() !== r.cues.map(c => c.number).join();
    data = r;
    if (!form.label) buildEdit();
    if (rebuild) buildCues();
    fill();
  }

  // Löschen erst beim zweiten Druck
  function askButton(text, question, hint, action) {
    let timer = 0;
    const b = button(text, hint, () => {
      if (timer) { clearTimeout(timer); timer = 0; action(); return; }
      b.textContent = question; b.classList.add("danger");
      timer = setTimeout(() => { timer = 0; b.textContent = text; b.classList.remove("danger"); }, 4000);
    });
    return b;
  }

  // Feld mit dem Wert vor der Änderung darunter. key ist sein Name in der Schnittstelle.
  function editField(parent, text, key, input, value) {
    field(parent, text, input);
    input.addEventListener("change", () => save({ [key]: value() }));
    parent.append(form[key + "_back"] = backButton(key));
    form[key] = input;
  }
  const backButton = (key) => button("", "Änderung zurücknehmen", () => save({ [key]: data.original[key] }), "sqback");
  const number = (input) => input.value === "" ? NaN : +input.value;
  const decimal = (value, min, max) => { const i = numInput(value, min, max); i.step = "any"; return i; };

  function buildEdit() {
    edit.textContent = "";
    const n = selected, head = el("div", "sqtitle");
    head.append(form.title = el("h3"), button("Go −", "Vorherige Cue", () => run("GoBack Sequence " + n)),
      button("Go +", "Nächste Cue", () => run("Go Sequence " + n), "go"),
      button("Off", "Sequenz ausschalten", () => run("Off Sequence " + n)), button("×", "Schließen", () => choose(0), "sqclose"));
    form.error = el("p", "sqerr");
    form.error.setAttribute("role", "alert");
    const main = el("div", "sqfields");
    const box = (cls) => { const b = el("div", cls || ""); main.append(b); return b; };
    editField(box("wide"), "Name", "label", textInput(""), () => form.label.value);
    editField(box(), "Priorität", "priority", selectInput(PRIORITIES), () => form.priority.value);
    editField(box(), "Speed Master", "speed_master", el("select"), () => +form.speed_master.value);
    const scale = box("wide"), quick = el("div", "sqscale");
    editField(scale, "Speed Master Multiplikator", "speed_scale", decimal(1, 0.01, 256), () => number(form.speed_scale));
    form.factors = FACTORS.map(([f, t]) => button(t, "Phaser " + (f === 1 ? "im normalen Tempo" : "mal " + num(f)), () => save({ speed_scale: f })));
    quick.append(...form.factors, form.speed_scale);       // das Zahlenfeld steht neben den Tasten
    scale.querySelector("label").append(quick);
    form.tempo = el("p", "hint wide"); main.append(form.tempo);
    const look = box("wide");
    form.color = palette((c) => save({ color: c }));
    look.append(el("span", "sqcap", "Appearance (eine laufende Cue mit eigener Farbe geht vor)"), form.color.box, form.color_back = backButton("color"));

    const exec = box("wide sqexec");
    form.slot = selectInput([]);
    field(exec, "Executor", form.slot);
    exec.append(button("Zuweisen", "Sequenz auf diesen Executor legen", () => command(`Assign Sequence ${n} Executor ${form.slot.value}`)));
    form.execs = el("p", "hint"); exec.append(form.execs);

    form.cues = el("div", "sqcues");
    const foot = el("div", "sqfoot");
    foot.append(el("p", "hint", "Änderungen gelten sofort. Eine neue Übertragung aus grandMA3 lässt sie stehen. Gelöschte Sequenzen und Cues kommen damit aber wieder, und Lichtwerte kommen immer aus grandMA3."),
      askButton("Sequenz löschen", "Wirklich löschen?", "Sequenz mit allen Cues löschen", () => command("Delete Sequence " + n)));
    edit.append(head, form.error, main, el("h4", "", "Cues"), form.cues, foot);
    form.masters = "";
  }

  function buildCues() {
    form.cues.textContent = "";
    form.cueRows = data.cues.map(c => {
      const row = el("div", "sqc"), change = (key, value) => save({ cues: { [c.number]: { [key]: value } } });
      const go = button(c.number, "Zu dieser Cue springen", () => run(`Goto Sequence ${selected} Cue ${c.number}`), "sqcno");
      const label = textInput("", "ohne Namen"), fade = decimal(0, 0), cmd = textInput("", 'Befehl beim Start, z. B. Off Sequence "Farbe*"');
      label.setAttribute("aria-label", "Name der Cue " + c.number);
      fade.setAttribute("aria-label", "Überblendzeit der Cue " + c.number + " in Sekunden");
      cmd.setAttribute("aria-label", "Befehl der Cue " + c.number); cmd.className = "sqcmd hidden";
      label.addEventListener("change", () => change("label", label.value));
      fade.addEventListener("change", () => change("fade", number(fade)));
      cmd.addEventListener("change", () => change("command", cmd.value));
      const colors = palette((color) => change("color", color));
      colors.box.classList.add("hidden");
      const look = button("", "Appearance der Cue", () => colors.box.classList.toggle("hidden"), "sqlook");
      look.setAttribute("aria-label", "Appearance der Cue " + c.number);
      const time = el("span", "sqfade"); time.append(fade, el("span", "", "s"));
      const back = button("↺", "", () => save({ cues: { [c.number]: cueOf(c.number).original } }), "sqcback hidden");
      row.append(go, look, label, time, button("Befehl", "Befehl beim Start der Cue", () => { cmd.classList.toggle("hidden"); if (!cmd.classList.contains("hidden")) cmd.focus(); }),
        back, askButton("×", "Löschen?", "Cue löschen", () => command(`Delete Sequence ${selected} Cue ${c.number}`)), colors.box, cmd);
      form.cues.append(row);
      return { number: c.number, row, label, fade, cmd, back, look, colors };
    });
  }
  const cueOf = (n) => data.cues.find(c => c.number === n);

  const put = (input, value) => { if (document.activeElement !== input) input.value = value; };
  function shownValue(key, v) {
    if (key === "speed_master") return v ? masterName(v) : "keiner";
    if (key === "speed_scale") return "× " + factorText(v);
    if (key === "color") return colorName(v);
    return v || "ohne Namen";
  }

  function fill() {
    put(form.label, data.label);
    put(form.priority, data.priority);
    fillMasters();
    put(form.speed_scale, Math.round(data.speed_scale * 10000) / 10000);
    form.factors.forEach((b, i) => b.classList.toggle("cur", FACTORS[i][0] === data.speed_scale));
    form.color.show(data.color);
    ["label", "priority", "speed_master", "speed_scale", "color"].forEach(key => {
      const back = form[key + "_back"], changed = key in data.original;
      back.classList.toggle("hidden", !changed);
      if (changed) back.textContent = "↺ vorher: " + shownValue(key, data.original[key]);
    });
    form.execs.textContent = data.executors.length ? "Liegt auf " + data.executors.join(", ") : "Liegt auf keinem Executor";
    form.cueRows.forEach(r => {
      const c = cueOf(r.number);
      put(r.label, c.label); put(r.fade, c.fade); put(r.cmd, c.command);
      if (c.command) r.cmd.classList.remove("hidden");
      r.colors.show(c.color); r.look.style.background = c.color;
      const before = Object.keys(c.original);
      r.back.classList.toggle("hidden", !before.length);
      r.back.title = "Änderung zurücknehmen, vorher: " + before.map(k => k === "fade" ? num(c.original[k]) + " s" : k === "color" ? "Farbe " + colorName(c.original[k]) : c.original[k] || "leer").join(", ");
    });
  }
  function fillMasters() {       // die Namen der Speed Master können sich nebenher ändern
    const opts = [["0", "keiner"], ...refOptions("speed")], key = JSON.stringify(opts), sel = form.speed_master;
    if (key !== form.masters && document.activeElement !== sel) {
      form.masters = key; sel.textContent = "";
      sel.append(...selectInput(opts).children);
    }
    put(sel, String(data.speed_master));
  }

  function tempoText() {
    if (!data.tempos.length) return "In dieser Sequenz läuft kein Phaser. Speed Master und Multiplikator ändern hier nichts.";
    const live = data.tempos.map(([speed, master]) => {
      const m = master && speedOf(master);
      return speed * (m ? m.bpm / 60 : 1) * data.speed_scale;
    });
    const min = Math.min(...live), max = Math.max(...live), round = (x) => num(Math.round(x * 10) / 10);
    let text = "Die Phaser laufen damit mit " + (min === max ? "" : round(min) + " bis ") + round(max) + " BPM";
    if (data.tempos.length === 1) {
      const [speed, master] = data.tempos[0], m = master && speedOf(master);
      text += ` (gespeichert ${num(speed)}${m ? ` × ${m.label} ${num(m.bpm)} ÷ 60` : ""} × ${num(data.speed_scale)})`;
    }
    return text + ".";
  }

  function syncEdit() {
    const s = selected && seqOf(selected);
    if (selected && !s) { choose(0); return; }
    if (!s) {
      if (!edit.firstChild) edit.append(el("p", "hint", "Eine Sequenz antippen, um sie zu bearbeiten."));
      return;
    }
    const key = JSON.stringify([s.label, s.priority, s.speed_master, s.speed_scale, s.color, !!s.changed, s.cues]);
    if (key !== loadedKey) { loadedKey = key; load(); }
    if (!data) return;
    const text = s.number + " " + title(s), tempo = tempoText();
    if (form.title.textContent !== text) form.title.textContent = text;
    if (form.tempo.textContent !== tempo) form.tempo.textContent = tempo;
    fillMasters();
    form.cueRows.forEach(r => r.row.classList.toggle("cur", r.number === s.current));
    const slots = state.executors.map(x => [state.page + "." + x.number, `${state.page}.${x.number} ${x.sequence === null ? "(leer)" : x.label}`]);
    const slotKey = JSON.stringify(slots);
    if (slotKey !== form.slots && document.activeElement !== form.slot) {
      const before = form.slot.value, free = state.executors.find(x => x.sequence === null);
      form.slots = slotKey; form.slot.textContent = "";
      form.slot.append(...selectInput(slots).children);
      form.slot.value = slots.some(x => x[0] === before) ? before : state.page + "." + (free || state.executors[0]).number;
    }
  }

  // ---------------------------------------------------------------- Fenster
  window.renderSequencesView = () => {
    if (!wrap) build();
    if (!wrap.parentNode) {
      $("view").textContent = ""; $("view").append(wrap);
      list.scrollTop = scroll;
    }
    syncList(); syncEdit();
  };
  window.openSequence = (n) => {
    if (currentView !== "sequences") toggleWindow("sequences");
    choose(n);
    const r = rows.get(n);
    if (r && !r.hidden) list.scrollTop = scroll = r.row.offsetTop - list.offsetTop - 60;
  };
  $("seqbtn").addEventListener("click", () => toggleWindow("sequences"));
})();
