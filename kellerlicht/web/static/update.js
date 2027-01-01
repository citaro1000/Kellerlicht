"use strict";
// Update-Knopf in der Kopfzeile. Nutzt $, el, api, openDialog und closeDialog aus app.js.
(() => {
  const btn = $("updatebtn");
  let u = null, body = null, loadedVersion = null, lastCheck = 0;
  const PHASES = { checking: "Suche nach Updates …", waiting: "Warte auf die fertige Version …",
                   install: "Neue Version wird installiert und geprüft …",
                   restart: "KellerLicht startet neu …" };
  const busy = () => !!u && u.phase !== "idle";

  function check() {
    lastCheck = Date.now();
    api("POST", "/api/update/check", {});
  }

  function phaseText() {
    return u.phase === "download" ? `Update wird geladen … ${u.progress} %` : PHASES[u.phase] || "";
  }

  function renderButton() {
    const installing = busy() && u.phase !== "checking";
    btn.textContent = installing ? phaseText() : u.available ? `⬆ Update ${u.latest}` : (u.current || "Update");
    btn.classList.toggle("new", u.available && !installing);
    btn.title = u.available ? `Version ${u.latest} installieren` : "Version anzeigen und nach Updates suchen";
  }

  function renderDialog() {
    if (!body || !body.isConnected) return;
    body.textContent = "";
    body.append(el("div", null, "Installiert: " + (u.current || "unbekannt")));
    if (u.latest) body.append(el("div", null, "Neueste Version auf GitHub: " + u.latest));
    if (u.phase === "waiting") body.append(el("div", "upinfo", "GitHub prüft " + u.latest + " noch. Sobald die Version fertig "
      + "ist, installiert KellerLicht sie von selbst und startet neu. Das Licht geht dabei für einige Sekunden aus."));
    else if (busy()) body.append(el("div", "upinfo", phaseText()));
    else if (u.available) {
      if (u.notes) body.append(el("pre", "upnotes", u.notes));
      if (u.blocked) body.append(el("div", "uperr", u.blocked));
      else body.append(el("div", "upwarn", "Beim Neustart geht das Licht für einige Sekunden aus. Laufende Sequenzen "
        + "und nicht gespeicherte Werte im Programmer sind danach weg. Die Show bleibt erhalten."));
      if (!u.blocked && !u.ready) body.append(el("div", "upinfo", "GitHub prüft diese Version noch. Du kannst trotzdem schon "
        + "installieren: KellerLicht wartet, bis sie fertig ist, und macht dann von selbst weiter."));
    } else if (u.latest && !u.error) body.append(el("div", "upinfo", "KellerLicht ist aktuell."));
    if (u.error) body.append(el("div", "uperr", u.error));

    const row = el("div", "actions");
    const again = el("button", "left", "Erneut prüfen");
    again.disabled = busy();
    again.addEventListener("click", check);
    const close = el("button", null, "Schließen");
    close.addEventListener("click", closeDialog);
    row.append(again, close);
    if (u.phase === "waiting") {
      const stop = el("button", null, "Nicht mehr warten");
      stop.addEventListener("click", () => api("POST", "/api/update/cancel", {}));
      row.append(stop);
    } else if (u.available && !u.blocked) {
      const go = el("button", "go", "Jetzt installieren");
      go.disabled = busy();
      go.addEventListener("click", () => { go.disabled = true; api("POST", "/api/update/install", { version: u.latest }); });
      row.append(go);
    }
    body.append(row);
  }

  btn.addEventListener("click", () => {
    if (!u) return;
    const d = $("dialog");
    d.textContent = "";
    body = el("div", "updialog");
    d.append(el("h3", null, "Update"), body);
    $("modal").classList.remove("hidden");
    renderDialog();
    if (!busy() && Date.now() - lastCheck > 30000) check();   // ein frisches Release soll sofort erscheinen
  });

  // ---------------------------------------------------------------- Testversion, Karte auf der Einstellungsseite
  let card = null;
  function renderCard() {
    if (!card || !card.isConnected || !u) return;
    card.textContent = "";
    const head = el("div", "shead");
    head.append(el("h3", "", "Testversion"));
    card.append(head, el("p", "shint", "Startet sofort den neuesten Stand von main, ohne auf Release, EXE und Tests zu warten. "
      + "Er kann Fehler haben. Das Licht geht beim Neustart für einige Sekunden aus."));
    if (u.testing) card.append(el("p", "upwarn", "Gerade läuft die Testversion " + u.current + ". Beim nächsten normalen Start "
      + "läuft wieder " + (u.installed || "die installierte Version") + "."));
    const row = el("div", "row"), go = el("button", "", "Update ohne GitHub-Prüfung");
    go.disabled = busy();
    go.addEventListener("click", () => { go.disabled = true; api("POST", "/api/update/test", { run: true }); });
    row.append(go);
    if (u.testing) {
      const back = el("button", "", "Zurück zu " + (u.installed || "installierter Version"));
      back.disabled = busy();
      back.addEventListener("click", () => { back.disabled = true; api("POST", "/api/update/test", { run: false }); });
      row.append(back);
    }
    card.append(row);
    if (busy()) card.append(el("div", "upinfo", phaseText()));
    else if (u.error) card.append(el("div", "uperr", u.error));
  }
  // Wird von settings.js beim Aufbau der Seite aufgerufen
  window.testUpdateCard = (parent) => { card = el("section", "scard"); parent.append(card); renderCard(); };

  window.addEventListener("kl-update", (ev) => {
    u = ev.detail;
    if (loadedVersion !== null && loadedVersion !== u.current) { location.reload(); return; }   // neue Oberfläche laden
    loadedVersion = u.current;
    renderButton();
    renderDialog();
    renderCard();
  });
})();
