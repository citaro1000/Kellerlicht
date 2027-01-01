"use strict";
// Fernzugriff übers Internet: Karte auf der Einstellungsseite und Abmelden-Knopf.

(() => {
  let badge, linkBox;

  function showStatus(s) {
    if (!badge) return;
    badge.textContent = s.text;
    badge.className = "sbadge " + (s.ok ? "ok" : s.text === "aus" ? "" : "err");
    linkBox.textContent = "";
    linkBox.classList.toggle("hidden", !s.url);
    if (!s.url) return;
    const a = el("a", "", s.url), copy = el("button", "", "Kopieren");
    a.href = s.url; a.target = "_blank"; a.rel = "noopener";
    copy.addEventListener("click", () => {
      const r = document.createRange(); r.selectNodeContents(a);      // geht auch ohne HTTPS
      getSelection().removeAllRanges(); getSelection().addRange(r);
      copy.textContent = document.execCommand("copy") ? "Kopiert" : "Markiert";
    });
    linkBox.append(a, copy);
  }

  function suggest() {
    const chars = "abcdefghjkmnpqrstuvwxyz23456789";     // ohne leicht verwechselbare Zeichen
    const pick = [...crypto.getRandomValues(new Uint32Array(16))].map(n => chars[n % chars.length]).join("");
    return pick.match(/.{4}/g).join("-");
  }

  function build(c, d) {
    c.textContent = "";
    const head = el("div", "shead");
    badge = el("span", "sbadge"); linkBox = el("div", "rlink");
    head.append(el("h3", "", "Fernzugriff"), badge);
    c.append(head, el("p", "shint", "Volle Bedienung übers Internet, geschützt durch ein Passwort. Im Heimnetz geht es weiter ohne."));
    if (d.remote) {
      c.append(linkBox, el("p", "shint rtext", "Du bist gerade über den Fernzugriff verbunden. Ändern lässt er sich nur im Heimnetz."));
      showStatus(d.status);
      return;
    }
    const mode = field(c, "Zugang", selectInput([["off", "Aus"], ["link", "Link über Cloudflare (ohne Konto)"],
      ["own", "Eigener Tunnel mit fester Adresse"]], d.mode));
    const note = el("p", "shint rtext"); c.append(note);
    const address = field(c, "Adresse des Tunnels", textInput(d.address, "https://kellerpi.beispiel.ts.net"));
    const pw = field(c, "Passwort", textInput("", d.has_password ? "gesetzt (leer lassen = behalten)" : "mindestens 10 Zeichen"));
    pw.autocomplete = "off"; pw.spellcheck = false;
    const row = el("div", "row"), gen = el("button", "", "Passwort vorschlagen"), ok = el("button", "go", "Übernehmen");
    const msg = el("span", "smsg"); msg.setAttribute("role", "status");
    gen.addEventListener("click", () => { pw.value = suggest(); msg.textContent = "Bitte notieren, es wird später nicht mehr angezeigt."; msg.className = "smsg warn"; });
    row.append(gen, ok); c.append(row, msg, linkBox);

    const update = () => {
      address.parentElement.classList.toggle("hidden", mode.value !== "own");
      note.classList.toggle("hidden", mode.value === "off");
      note.textContent = mode.value === "link"
        ? "Lädt beim ersten Mal das Programm cloudflared von GitHub. Der Link ändert sich bei jedem Start von KellerLicht, auch nach einem Update."
        : `Für Tailscale auf diesem Rechner einmal ausführen: tailscale funnel --bg ${d.port}. Andere Tunnel auf http://127.0.0.1:${d.port} zeigen lassen.`;
    };
    mode.addEventListener("change", update); update();

    ok.addEventListener("click", async () => {
      ok.disabled = true; msg.textContent = "Speichert …"; msg.className = "smsg";
      try {
        const j = await api("PUT", "/api/remote", { mode: mode.value, address: address.value, password: pw.value });
        if (!j.ok) { msg.textContent = j.msg || "Speichern fehlgeschlagen"; msg.className = "smsg err"; return; }
        build(c, j);
      } catch (e) { msg.textContent = "Keine Verbindung zu KellerLicht"; msg.className = "smsg err"; }
      finally { ok.disabled = false; }
    });
    showStatus(d.status);
  }

  // Wird von settings.js beim Aufbau der Seite aufgerufen
  window.remoteCard = (parent) => {
    const c = el("section", "scard"); parent.append(c);
    api("GET", "/api/remote").then(d => { if (d.ok) build(c, d); else c.remove(); }).catch(() => c.remove());
  };

  window.addEventListener("kl-remote", (ev) => showStatus(ev.detail));
  api("GET", "/api/remote").then(d => $("logoutbtn").classList.toggle("hidden", !d.remote)).catch(() => {});
  $("logoutbtn").addEventListener("click", async () => { await api("POST", "/logout"); location.reload(); });
})();
