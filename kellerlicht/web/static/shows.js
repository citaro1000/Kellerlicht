"use strict";
// Show-Fenster: Shows speichern, laden, als Datei weitergeben und mit anderen Rechnern austauschen.
// Benutzt $, el, textInput und closeDialog aus app.js.

let showName = "", showWin = null;   // showWin: Daten des offenen Fensters

function showMessage(m) {            // Nachrichten vom Server
  if (m.type === "show") {
    showName = m.name;
    $("showbtn").textContent = "Show: " + (m.name || "nicht gespeichert");
  }
  if (m.transferred) offerShow(m.transferred);
  if (showWinOpen()) reloadShows();
}

// Eine Übertragung aus grandMA3 legt die Show nur ab. Bis sie geladen ist, läuft der alte Stand weiter.
function offerShow(name) {
  const bar = $("readybar"), text = el("span", "", `Show „${name}“ ist aus grandMA3 angekommen, aber noch nicht geladen.`);
  const close = () => bar.classList.add("hidden");
  bar.textContent = "";
  bar.append(text, showButton("Jetzt laden", async () => {
    const j = await showCall("POST", "/api/shows/load", { name });
    if (j.ok) close(); else text.textContent = j.msg || "Laden hat nicht geklappt";
  }, "go"), showButton("Später", close));
  bar.classList.remove("hidden");
}
const showWinOpen = () => showWin && showWin.root.isConnected && !$("modal").classList.contains("hidden");

async function showCall(method, url, body) {
  // Wie api(), aber die Meldung steht im Fenster statt in der verdeckten Kommandozeile
  let j;
  try {
    const opt = { method };
    if (body instanceof FormData) opt.body = body;
    else if (body) { opt.body = JSON.stringify(body); opt.headers = { "Content-Type": "application/json" }; }
    j = await (await fetch(url, opt)).json();
  } catch (e) { j = { ok: false, msg: "Keine Verbindung zu KellerLicht" }; }
  return j;
}
async function showDo(method, url, body) {
  setShowMsg("Einen Moment …", true);
  const j = await showCall(method, url, body);
  setShowMsg(j.msg || "", j.ok);
  await reloadShows();
  return j;
}
function setShowMsg(text, ok) {
  if (!showWin) return;
  showWin.msg.textContent = text; showWin.msg.classList.toggle("err", !ok);
}

const showDate = (iso) => iso ? new Date(iso).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "";
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const showInfo = (s) => [showDate(s.saved_at), count(s.fixtures, "Gerät", "Geräte"), count(s.sequences, "Sequenz", "Sequenzen")].filter(Boolean).join(" · ");

function showButton(text, fn, cls) {
  const b = el("button", cls || "", text);
  b.addEventListener("click", async () => { b.disabled = true; await fn(); b.disabled = false; });
  return b;
}
function sureButton(text, question, fn) {   // erst beim zweiten Klick ausführen
  const b = el("button", "", text);
  let timer = null;
  b.addEventListener("click", async () => {
    if (timer) { clearTimeout(timer); timer = null; b.disabled = true; await fn(); b.disabled = false; }
    else timer = setTimeout(() => { timer = null; b.textContent = text; b.classList.remove("sure"); }, 4000);
    b.textContent = timer ? question : text; b.classList.toggle("sure", !!timer);
  });
  return b;
}
function showRow(s, title, info) {
  const r = el("div", "showrow"), w = el("div", "what");
  w.append(el("b", "", title), el("small", "", info));
  r.append(w);
  return r;
}

function openShows() {
  const d = el("div", "shows"); $("dialog").replaceChildren(d);
  const w = showWin = { root: d, msg: el("div", "msg"), note: el("p", "note"), list: el("div"), peerBox: el("div"), backups: el("div"),
                        name: textInput(showName, "Name der Show"), peers: [], sendOpen: null, data: null };
  w.name.type = "text"; w.name.maxLength = 80;
  w.msg.setAttribute("role", "status");
  [w.list, w.peerBox].forEach(b => { b.style.display = "grid"; b.style.gap = "4px"; });
  d.append(el("h3", "", "Show"), w.msg);

  const save = () => showDo("POST", "/api/shows/save", { name: w.name.value.trim() });
  w.name.addEventListener("keydown", (ev) => { if (ev.key === "Enter") save(); });
  const top = el("div", "bar");
  top.append(w.name, showButton("Speichern", save, "go"),
             sureButton("Neue leere Show", "Wirklich neu anfangen?", () => showDo("POST", "/api/shows/new", { name: w.name.value.trim() })));
  d.append(top, w.note);

  const file = el("input", "hidden"); file.type = "file"; file.accept = ".klshow,.json";
  file.addEventListener("change", async () => {
    if (!file.files[0]) return;
    const fd = new FormData(); fd.append("file", file.files[0]);
    await showDo("POST", "/api/shows/import", fd); file.value = "";
  });
  const listBar = el("div", "bar");
  listBar.append(showButton("Showdatei importieren …", () => file.click()), file);
  d.append(el("h4", "", "Gespeicherte Shows"), w.list, listBar);

  const addr = textInput("", "Adresse, falls ein Rechner fehlt, z. B. 192.168.1.20"); addr.type = "text";
  const add = async () => {
    if (!addr.value.trim()) return;
    const j = await showCall("POST", "/api/peers", { address: addr.value });
    if (j.ok) { addr.value = ""; await searchPeers(); } else setShowMsg(j.msg, false);
  };
  addr.addEventListener("keydown", (ev) => { if (ev.key === "Enter") add(); });
  const peerBar = el("div", "bar");
  peerBar.append(addr, showButton("Hinzufügen", add), showButton("Neu suchen", searchPeers));
  d.append(el("h4", "", "Andere Rechner im Netzwerk"), w.peerBox, peerBar);

  const ma3File = el("input", "hidden"); ma3File.type = "file"; ma3File.accept = ".mvr,.xml"; ma3File.multiple = true;
  ma3File.addEventListener("change", async () => { await sendMa3Files([...ma3File.files]); ma3File.value = ""; });
  const plugin = el("a"); plugin.href = "/api/ma3/plugin"; plugin.download = "KellerLicht.xml";
  const ma3Bar = el("div", "bar");
  ma3Bar.append(showButton("Plugin herunterladen", () => plugin.click()),
                showButton("Exporte auswählen …", () => ma3File.click()), ma3File);
  d.append(el("h4", "", "Aus grandMA3 übernehmen"),
           el("p", "note", "Importiert deine eigene Show: Das Plugin in grandMA3 onPC importieren und antippen, es schickt Patch und Programmierung hierher. "
              + "Ohne Plugin den Patch (MVR) und den Data Pool (XML) dort exportieren und beide Dateien hier zusammen auswählen."), ma3Bar,
           el("p", "note", "KellerLicht steht in keiner Verbindung zu MA Lighting. grandMA3 ist eine Marke der MA Lighting Technology GmbH."));

  const det = el("details"); det.append(el("summary", "", "Sicherungen (überschriebene, gelöschte und verdrängte Stände)"), w.backups);
  const actions = el("div", "actions"); actions.append(showButton("Schließen", closeDialog));
  d.append(det, actions);
  $("modal").classList.remove("hidden");
  reloadShows(); searchPeers();
}

async function sendMa3Files(files) {
  if (!files.length) return;
  const kind = (f) => f.name.toLowerCase().endsWith(".mvr") ? "mvr" : "xml";
  if (new Set(files.map(kind)).size !== files.length) {
    setShowMsg("Bitte höchstens eine MVR- und eine XML-Datei auswählen", false); return;
  }
  const name = (files.find(f => kind(f) === "mvr") || files[0]).name.replace(/\.[^.]+$/, "");
  const query = "?show=" + encodeURIComponent(name);
  setShowMsg("Dateien werden übernommen …", true);
  for (const [i, f] of files.entries()) {
    let j;
    try {
      j = await (await fetch(`/api/ma3/file${query}&kind=${kind(f)}${i ? "" : "&first=1"}`,
                             { method: "POST", body: f, headers: { "Content-Type": "application/octet-stream" } })).json();
    } catch (e) { j = { ok: false, msg: "Keine Verbindung zu KellerLicht" }; }
    if (!j.ok) { setShowMsg(j.msg, false); return; }
  }
  await showDo("POST", "/api/ma3/finish" + query);
}

async function reloadShows() {
  const w = showWin, j = await showCall("GET", "/api/shows");
  if (w !== showWin) return;
  if (!j.ok) { setShowMsg(j.msg, false); return; }
  if (w.data && w.data.current.name !== j.current.name) w.name.value = j.current.name;
  w.data = j;
  renderShowList(); renderPeers();
}

function renderShowList() {
  const w = showWin, { shows, backups, current } = w.data;
  w.note.textContent = !current.name ? "Diese Show hat noch keinen Namen. Zum Teilen einmal speichern."
    : current.changed ? "Seit dem letzten Speichern geändert." : "Alles gespeichert.";
  w.note.classList.toggle("warn", current.changed);
  w.list.textContent = "";
  if (!shows.length) w.list.append(el("p", "note", "Noch keine Show gespeichert."));
  shows.forEach(s => {
    const r = showRow(s, s.name, showInfo(s) + (s.current ? " · läuft gerade" : ""));
    r.classList.toggle("current", s.current);
    r.append(sureButton(s.current ? "Zurücksetzen" : "Laden", s.current ? "Gespeicherten Stand laden?" : "Licht wechselt. Laden?",
                        () => showDo("POST", "/api/shows/load", { name: s.name })));
    r.append(showButton("Senden", () => { w.sendOpen = w.sendOpen === s.name ? null : s.name; renderShowList(); }));
    const dl = el("a"); dl.href = "/api/shows/file?name=" + encodeURIComponent(s.name); dl.download = s.name + ".klshow";
    r.append(showButton("Als Datei", () => dl.click()));
    r.append(sureButton("Löschen", "Wirklich löschen?", () => showDo("DELETE", "/api/shows?name=" + encodeURIComponent(s.name))));
    if (w.sendOpen === s.name) {
      const t = el("div", "targets");
      const ready = w.peers.filter(p => p.shows);
      t.append(el("small", "", ready.length ? "Senden an:" : "Kein anderer Rechner mit KellerLicht gefunden."));
      ready.forEach(p => {
        const send = async () => { await showDo("POST", "/api/peers/send", { address: p.address, name: s.name }); loadPeer(p); };
        const there = p.shows.find(x => x.name.toLowerCase() === s.name.toLowerCase());
        t.append(there && there.hash !== s.hash
          ? sureButton(p.name, `Stand vom ${showDate(there.saved_at)} dort ersetzen?`, send) : showButton(p.name, send));
      });
      r.append(t);
    }
    w.list.append(r);
  });
  w.backups.textContent = "";
  if (!backups.length) w.backups.append(el("p", "note", "Noch keine Sicherungen."));
  backups.forEach(s => {
    const r = showRow(s, s.show, showInfo(s));
    r.append(sureButton("Laden", "Licht wechselt. Laden?", () => showDo("POST", "/api/shows/load", { name: s.name, backup: true })));
    w.backups.append(r);
  });
}

async function searchPeers() {
  const w = showWin;
  w.searching = true; renderPeers();
  const j = await showCall("GET", "/api/peers");
  if (w !== showWin) return;
  w.searching = false; w.peers = j.peers || [];
  renderPeers();
  await Promise.all(w.peers.map(loadPeer));
}
async function loadPeer(p) {
  const w = showWin, j = await showCall("GET", "/api/peers/shows?address=" + encodeURIComponent(p.address));
  if (w !== showWin) return;
  if (j.ok) { p.name = j.name; p.shows = j.shows; p.error = null; } else { p.shows = null; p.error = j.msg; }
  renderPeers(); if (w.data) renderShowList();
}

function renderPeers() {
  const w = showWin, box = w.peerBox, mine = w.data ? w.data.shows : [];
  box.textContent = "";
  if (w.searching) { box.append(el("p", "note", "Suche andere Rechner …")); return; }
  if (!w.peers.length) box.append(el("p", "note", "Kein anderer Rechner gefunden. Läuft KellerLicht dort im selben Netzwerk?"));
  w.peers.forEach(p => {
    const h = el("div", "peerhead"); h.append(el("span", "", p.name), el("small", "", p.address));
    if (p.manual) h.append(showButton("Entfernen", async () => {
      await showCall("DELETE", "/api/peers?address=" + encodeURIComponent(p.address)); await searchPeers(); }));
    box.append(h);
    if (p.error) box.append(el("p", "note warn", p.error));
    else if (!p.shows) box.append(el("p", "note", "Lade Liste …"));
    else if (!p.shows.length) box.append(el("p", "note", "Dort ist noch keine Show gespeichert."));
    (p.shows || []).forEach(s => {
      const here = mine.find(x => x.name.toLowerCase() === s.name.toLowerCase());
      const same = here && here.hash === s.hash;
      const r = showRow(s, s.name, showInfo(s) + (same ? " · hier schon vorhanden" : here ? " · hier liegt ein anderer Stand" : ""));
      const get = () => showDo("POST", "/api/peers/fetch", { address: p.address, name: s.name });
      if (!same) r.append(here ? sureButton("Holen", `Stand vom ${showDate(here.saved_at)} hier ersetzen?`, get) : showButton("Holen", get));
      box.append(r);
    });
  });
}

document.getElementById("showbtn").addEventListener("click", openShows);   // $ gibt es erst nach app.js
