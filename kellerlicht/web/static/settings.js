"use strict";
// Einstellungsseite: DMX-Ausgänge und Programm. Änderungen gelten nach „Speichern“ sofort (außer dem Port).

(() => {
  const page = $("settings");
  const OUT_NAMES = { usb: "USB-DMX", fx5: "FX5", sacn: "sACN", uart: "GPIO-DMX" };
  let inputs = {};       // "sacn.priority" -> Eingabefeld
  let badges = {};       // Ausgang -> Statusanzeige
  let unicastBox, message, fx5Found;

  function mark(name) {
    Object.entries(inputs).forEach(([k, i]) => i.classList.toggle("bad", k === name));
    unicastBox.classList.toggle("bad", name === "sacn.unicast");
    const target = name === "sacn.unicast" ? unicastBox : inputs[name];
    if (target) target.scrollIntoView({ block: "nearest" });
  }
  function say(text, cls) { message.textContent = text; message.className = "smsg " + (cls || ""); }

  async function showLicense() {
    let text;
    try {
      const r = await fetch("/static/LICENSE.txt");
      if (!r.ok) throw new Error(r.status);
      text = (await r.text()).replace(/\r/g, "").replace(/([^\n])\n(?!\n)/g, "$1 ");      // Absätze ohne feste Zeilenumbrüche
    } catch (e) { say("Der Lizenztext ließ sich nicht laden.", "err"); return; }
    const d = $("dialog"); d.textContent = "";
    const box = el("pre", "upnotes license", text), actions = el("div", "actions");
    const ok = el("button", "", "Schließen"); ok.addEventListener("click", closeDialog);
    actions.append(ok);
    d.append(el("h3", "", "Lizenz von KellerLicht"), box, actions);
    $("modal").classList.remove("hidden");
  }

  function card(title, hint, out) {
    const c = el("section", "scard"), head = el("div", "shead");
    head.append(el("h3", "", title));
    if (out) { badges[out] = el("span", "sbadge"); head.append(badges[out]); }
    c.append(head);
    if (hint) c.append(el("p", "shint", hint));
    page.querySelector(".scards").append(c);
    return c;
  }
  function add(parent, name, label, input, hint) {
    field(parent, label, input);
    if (hint) input.after(el("small", "", hint));
    return inputs[name] = input;
  }
  function toggle(parent, name, label, value) {
    const l = el("label", "stoggle"), i = el("input");
    i.type = "checkbox"; i.checked = value;
    l.append(i, el("span", "", label)); parent.append(l);
    return inputs[name] = i;
  }
  function pair(parent) { const d = el("div", "two"); parent.append(d); return d; }

  // Der eingestellte Wert bleibt wählbar, auch wenn das Gerät gerade nicht da ist
  function fillSelect(select, options, value) {
    if (!options.some(([v]) => v === value)) options.push([value, value + " (nicht gefunden)"]);
    select.textContent = "";
    options.forEach(([v, t]) => { const o = el("option", "", t); o.value = v; select.append(o); });
    select.value = value;
  }
  const portText = (p) => p.device + (p.text ? " – " + p.text : "");
  function fillDevices(d, usb, uart, ip) {
    fx5Found.textContent = d.fx5.length ? "Angeschlossen: " + d.fx5.join(", ") : "Kein FX5-Interface angeschlossen";
    const ftdiFirst = [...d.ports].sort((a, b) => b.ftdi - a.ftdi);
    fillSelect(inputs["usb_dmx.device"], [["auto", "Automatisch (erstes FTDI-Interface)"],
      ...ftdiFirst.map(p => [p.device, portText(p)])], usb);
    fillSelect(inputs["uart.device"], d.ports.filter(p => !p.ftdi).map(p => [p.device, portText(p)]), uart);
    fillSelect(inputs["sacn.bind_ip"], [["", "Automatisch"],
      ...d.networks.map(n => [n.ip, n.ip + (n.name ? " (" + n.name + ")" : "")])], ip);
  }

  function unicastRow(universe, ip) {
    const row = el("div", "urow"), uni = numInput(universe, 1, 63999), addr = textInput(ip, "z. B. 192.168.1.50");
    uni.placeholder = "Univ."; uni.setAttribute("aria-label", "Universum"); addr.setAttribute("aria-label", "IP-Adresse");
    const del = el("button", "", "✕"); del.title = "Ziel entfernen";
    del.addEventListener("click", () => row.remove());
    row.append(uni, addr, del); unicastBox.append(row);
    return uni;
  }

  function build(d) {
    const s = d.settings;
    inputs = {}; badges = {};
    page.textContent = "";
    const head = el("div", "stitle");
    head.append(el("h2", "", "Einstellungen"));
    page.append(head, el("div", "scards"));

    let c = card("USB-DMX-Interface", "Interface mit FTDI-Chip, z. B. Enttec Open DMX USB oder DMX USB Pro.", "usb");
    toggle(c, "usb_dmx.enabled", "DMX über USB ausgeben", s.usb_dmx.enabled);
    add(c, "usb_dmx.device", "Anschluss", el("select"));
    const scan = el("button", "sscan", "Geräte neu suchen");
    scan.addEventListener("click", rescan); c.append(scan);
    let two = pair(c);
    add(two, "usb_dmx.type", "Bauart", selectInput([["auto", "Automatisch"], ["open", "Open DMX / RS485-Kabel"],
      ["pro", "DMX USB Pro"]], s.usb_dmx.type));
    add(two, "usb_dmx.universe", "Universum", numInput(s.usb_dmx.universe, 1, 63999));

    c = card("FX5-Interface", "Auch für Interfaces von Digital Enlightenment und Nodle U1. Braucht keinen Treiber.", "fx5");
    toggle(c, "fx5.enabled", "DMX über FX5 ausgeben", s.fx5.enabled);
    fx5Found = el("div", "slabel"); c.append(fx5Found);
    const scanFx5 = el("button", "sscan", "Geräte neu suchen");
    scanFx5.addEventListener("click", rescan); c.append(scanFx5);
    add(pair(c), "fx5.universe", "Universum", numInput(s.fx5.universe, 1, 63999));

    c = card("sACN (Netzwerk)", "Sendet alle gepatchten Universen an Netzwerk-Nodes.", "sacn");
    toggle(c, "sacn.enabled", "DMX über das Netzwerk ausgeben", s.sacn.enabled);
    add(c, "sacn.bind_ip", "Netzwerk", el("select"), "Bei mehreren Netzwerken das mit den Nodes wählen.");
    two = pair(c);
    add(two, "sacn.source_name", "Quellname", textInput(s.sacn.source_name));
    add(two, "sacn.priority", "Priorität (0–200)", numInput(s.sacn.priority, 0, 200));
    c.append(el("div", "slabel", "Unicast-Ziele: Universum direkt an eine IP-Adresse statt per Multicast"));
    unicastBox = el("div", "ubox"); c.append(unicastBox);
    Object.entries(s.sacn.unicast).forEach(([u, ip]) => unicastRow(u, ip));
    const plus = el("button", "sscan", "+ Ziel");
    plus.addEventListener("click", () => unicastRow("", "").focus()); c.append(plus);

    c = card("GPIO-DMX (Raspberry Pi)", "Über GPIO14 und einen RS485-Treiber wie MAX485. Noch nicht an Hardware getestet.", "uart");
    toggle(c, "uart.enabled", "DMX über GPIO ausgeben", s.uart.enabled);
    two = pair(c);
    add(two, "uart.device", "Anschluss", el("select"));
    add(two, "uart.universe", "Universum", numInput(s.uart.universe, 1, 63999));
    c.classList.toggle("hidden", d.windows && !s.uart.enabled);

    window.remoteCard(page.querySelector(".scards"));

    c = card("Programm");
    two = pair(c);
    add(two, "fps", "Bildrate (1–44 pro Sekunde)", numInput(s.fps, 1, 44));
    add(two, "http_port", "Port der Oberfläche", numInput(s.http_port, 1, 65535), "Gilt ab dem nächsten Start.");
    const files = el("dl", "sfiles");
    [["Show", d.files.show], ["Bibliothek", d.files.library], ["Einstellungen", d.files.config]]
      .forEach(([k, v]) => files.append(el("dt", "", k), el("dd", "", v)));
    c.append(files, el("p", "shint", "KellerLicht ist ein privates Hobbyprojekt und steht in keiner Verbindung zu MA Lighting. "
      + "grandMA3 und MA Lighting sind Marken der MA Lighting Technology GmbH und werden nur genannt, um die Kompatibilität zu beschreiben."));
    const lic = el("button", "", "Lizenz anzeigen"); lic.addEventListener("click", showLicense);
    c.append(el("p", "shint", "Lizenz: MIT mit Commons Clause, Copyright Citaro1000. Kostenlos nutzen, ändern und weitergeben ist erlaubt, verkaufen nicht."), lic);

    window.testUpdateCard(page.querySelector(".scards"));

    const bar = el("div", "sbar");
    message = el("span", "smsg"); message.setAttribute("role", "status");
    const cancel = el("button", "", "Schließen"); cancel.addEventListener("click", close);
    const ok = el("button", "go", "Speichern"); ok.addEventListener("click", () => save(ok));
    bar.append(message, cancel, ok); page.append(bar);

    fillDevices(d, s.usb_dmx.device, s.uart.device, s.sacn.bind_ip);
    outputs = d.outputs; window.renderOutputs();
    if (d.restart) say(`Port ${s.http_port} gilt nach einem Neustart von KellerLicht.`, "warn");
  }

  function collect() {
    const res = { sacn: { unicast: {} }, uart: {}, usb_dmx: {}, fx5: {} };
    for (const [name, i] of Object.entries(inputs)) {
      const value = i.type === "checkbox" ? i.checked : i.type === "number" ? (i.value === "" ? null : +i.value) : i.value;
      const [a, b] = name.split(".");
      if (b) res[a][b] = value; else res[a] = value;
    }
    for (const row of unicastBox.children) {
      const [uni, ip] = [...row.querySelectorAll("input")].map(i => i.value.trim());
      if (!uni && !ip) continue;
      if (uni in res.sacn.unicast) throw new Error(`Unicast: Universum ${uni} ist doppelt eingetragen`);
      res.sacn.unicast[uni] = ip;
    }
    return res;
  }

  async function save(button) {
    let body;
    try { body = collect(); } catch (e) { mark("sacn.unicast"); say(e.message, "err"); return; }
    button.disabled = true; say("Speichert …");
    try {
      const j = await api("PUT", "/api/settings", body);
      if (!j.ok) { mark(j.field); say(j.msg || "Speichern fehlgeschlagen", "err"); return; }
      const top = page.scrollTop;
      build(j); page.scrollTop = top;
      if (!j.restart) say("Gespeichert", "ok");
    } catch (e) { say("Keine Verbindung zu KellerLicht", "err"); }
    finally { button.disabled = false; }
  }

  async function rescan() {
    try {
      const d = await api("GET", "/api/settings");
      fillDevices(d, inputs["usb_dmx.device"].value, inputs["uart.device"].value, inputs["sacn.bind_ip"].value);
      const n = d.ports.filter(p => p.ftdi).length;
      const found = [...(n ? [n + " × FTDI"] : []), ...d.fx5];
      say(found.length ? "Gefunden: " + found.join(", ") : "Kein USB-DMX-Interface gefunden", found.length ? "ok" : "warn");
    } catch (e) { say("Keine Verbindung zu KellerLicht", "err"); }
  }

  async function open() {
    try { build(await api("GET", "/api/settings")); }
    catch (e) { logLine({ cmd: "Einstellungen", ok: false, msg: "Keine Verbindung zu KellerLicht" }); return; }
    page.classList.remove("hidden");
    inputs["usb_dmx.enabled"].focus();
  }
  function close() { page.classList.add("hidden"); $("settingsbtn").focus(); }

  // Wird auch von app.js aufgerufen, sobald sich am Zustand eines Ausgangs etwas ändert
  window.renderOutputs = () => {
    const bad = Object.keys(OUT_NAMES).filter(k => outputs[k] && !outputs[k].ok);
    $("settingsbtn").classList.toggle("err", bad.length > 0);
    $("settingsbtn").title = bad.length ? bad.map(k => OUT_NAMES[k] + ": " + outputs[k].text).join("\n")
                                        : "Ausgänge, Netzwerk und Programm einstellen";
    for (const [k, b] of Object.entries(badges)) {
      const o = outputs[k];
      b.textContent = o ? o.text : "aus";
      b.className = "sbadge " + (o ? (o.ok ? "ok" : "err") : "");
    }
  };

  $("settingsbtn").addEventListener("click", open);
  page.addEventListener("keydown", (ev) => { if (ev.key === "Escape") close(); });
  window.renderOutputs();
})();
