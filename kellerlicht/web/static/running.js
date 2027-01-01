"use strict";
// Laufende Cues: kurze Liste in der Seitenleiste und große Übersicht im Hauptfenster (View "running").
// Der Status kommt zehnmal je Sekunde. Zeilen bleiben deshalb stehen und werden nur aktualisiert, sonst gingen Klicks verloren.

const clock = (sec) => {
  const s = Math.floor(sec), two = (n) => String(n).padStart(2, "0");
  return (s >= 3600 ? Math.floor(s / 3600) + ":" + two(Math.floor(s / 60) % 60) : Math.floor(s / 60)) + ":" + two(s % 60);
};
const cueText = (n, label) => "Cue " + n + (label ? " " + label : "");

function runButton(text, title, line) {
  const b = el("button", "", text);
  b.title = title;
  b.addEventListener("click", () => run(line));
  return b;
}

// Zeilen in box an state.running angleichen: fehlende anlegen, beendete entfernen
function syncRows(box, make, update) {
  const rows = new Map([...box.children].map(r => [+r.dataset.seq, r]));
  state.running.forEach((r, i) => {
    let row = rows.get(r.sequence);
    if (!row) { row = make(r.sequence); row.dataset.seq = r.sequence; }
    rows.delete(r.sequence);
    if (box.children[i] !== row) box.insertBefore(row, box.children[i] || null);
    update(row, r);
  });
  rows.forEach(row => row.remove());
}
function setText(row, cls, text) {
  const e = row.querySelector(cls);
  e.textContent = text; e.title = text;
}
function fadeBar(row, r) {
  const fading = r.fade_left > 0;
  row.classList.toggle("fading", fading);
  row.querySelector(".runbar i").style.width = (fading ? 100 * (1 - r.fade_left / r.fade) : 100) + "%";
}

function renderRunning() {
  const n = state.running.length;
  $("runtitle").textContent = "Laufende Cues" + (n ? " (" + n + ")" : "");
  $("runbtn").classList.toggle("cur", currentView === "running");
  $("running").classList.toggle("none", !n);
  syncRows($("runlist"), (seq) => {
    const row = el("div", "runrow"), info = el("div", "runinfo"), bar = el("div", "runbar");
    bar.append(el("i"));
    info.append(el("b", "rname"), el("span", "rcue chip"), bar);
    row.append(info, runButton("Off", "Sequenz ausschalten", "Off Sequence " + seq));
    return row;
  }, (row, r) => {
    paint(row, seqColor(seqOf(r.sequence)));
    setText(row, ".rname", r.label);
    setText(row, ".rcue", cueText(r.cue, r.cue_label));
    fadeBar(row, r);
  });
}

function renderRunningView() {
  const view = $("view");
  let wrap = view.querySelector(".running");
  if (!wrap) {
    view.textContent = "";
    wrap = el("div", "running");
    const head = el("div", "runhead");
    ["Sequenz", "Cue", "Nächste Cue", "Läuft seit", "Master"].forEach(t => head.append(el("span", "", t)));
    head.append(runButton("Alle aus", "Alle Sequenzen ausschalten", "Off"));
    wrap.append(head, el("div", "runrows"), el("p", "hint", "Gerade läuft keine Cue."));
    view.append(wrap);
  }
  wrap.classList.toggle("none", !state.running.length);
  syncRows(wrap.querySelector(".runrows"), (seq) => {
    const row = el("div", "runline");
    row.innerHTML = '<div class="rseq"><b class="rname"></b><small class="rexec"></small></div>' +
      '<div class="rcur"><b class="rcue chip"></b><div class="runbar"><i></i></div><small class="rinfo"></small></div>' +
      '<span class="rnext"></span><span class="rtime"></span>' +
      '<div class="rmaster"><input type="range" min="0" max="100" aria-label="Master"><b class="rval"></b></div><div class="rkeys"></div>';
    const f = row.querySelector("input");
    f.addEventListener("input", () => { f.movedAt = Date.now(); send({ master: { sequence: seq, value: +f.value } }); });
    row.querySelector(".rkeys").append(runButton("Go −", "Vorherige Cue", "GoBack Sequence " + seq),
      runButton("Go +", "Nächste Cue", "Go Sequence " + seq), runButton("Off", "Sequenz ausschalten", "Off Sequence " + seq));
    return row;
  }, (row, r) => {
    paint(row, seqColor(seqOf(r.sequence)));
    setText(row, ".rname", r.sequence + " " + r.label);
    setText(row, ".rexec", r.executors.length ? "Executor " + r.executors.join(", ") : "ohne Executor");
    setText(row, ".rcue", cueText(r.cue, r.cue_label));
    setText(row, ".rinfo", [r.fade_left > 0 ? "Überblendung noch " + r.fade_left.toFixed(1).replace(".", ",") + " s" : "",
                            r.phasers ? "Phaser" : "", r.flash ? "Flash" : ""].filter(Boolean).join(" · "));
    setText(row, ".rnext", r.next === null ? "–" : cueText(r.next, r.next_label));
    setText(row, ".rtime", clock(r.elapsed));
    fadeBar(row, r);
    const f = row.querySelector("input");
    if (Date.now() - (f.movedAt || 0) > 1000) f.value = r.master; // beim Ziehen nicht zurückspringen
    setText(row, ".rval", Math.round(r.output) + " %");       // bei Flash und Swap anders als der Fader
    row.classList.toggle("dark", r.output <= 0);
    row.querySelector(".rkeys button").disabled = r.first;
  });
}

$("runbtn").addEventListener("click", () => { toggleWindow("running"); renderRunning(); });
