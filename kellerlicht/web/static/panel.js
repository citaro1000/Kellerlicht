"use strict";
// Bedienseite für Gäste. Die Seite kennt nur ihre Elemente; was sie auslösen, weiß allein der Server (panel.py).
// Läuft auch auf alten iPads und Handys: nur ES5, und nichts aus dem DOM, das Safari erst spät gelernt hat.

(function () {
  function $(id) { return document.getElementById(id); }
  var stage = $("stage"), area = $("area");
  var ws = null, page = null, pageText = "", version = null, state = { warnings: [], elements: {} };
  var connected = false, waited = false;      // „keine Verbindung“ erst nach kurzer Zeit melden
  var current = null;                         // angezeigte Seite
  var busy = {};                              // Fader, Farbfeld -> bis wann der eigene Wert gilt
  var picked = {};                            // Farbfeld -> Funktion, die nach der Antwort des Servers weitermacht

  function send(msg) {
    if (ws) { if (ws.readyState === 1) ws.send(JSON.stringify(msg)); return; }
    queue.push(msg);                           // noch kein WebSocket: nicht warten, sonst ginge ein früher Druck verloren
    if (polling) poll(); else startPolling();
  }
  function each(selector, fn) { Array.prototype.forEach.call(stage.querySelectorAll(selector), fn); }
  function mark(n, cls, on) { if (on) n.classList.add(cls); else n.classList.remove(cls); }
  function isBusy(id) { return (busy[id] || 0) > Date.now(); }

  function receive(m) {
    if (m.type === "page") {
      if (version !== null && version !== m.version) { location.reload(); return; }   // KellerLicht wurde aktualisiert
      version = m.version;
      var text = JSON.stringify(m);
      if (text !== pageText) { pageText = text; page = m; renderPage(); }
    } else if (m.type === "state") { syncClock(m.now); state = m; renderState(); }
    else if (m.type === "color_done") { var next = picked[m.id]; delete picked[m.id]; if (next) next(); }
    else if (m.type === "error") toast("Das hat nicht geklappt: " + m.text);
  }
  function lose() {
    connected = false; busy = {}; picked = {};
    setTimeout(function () { if (!connected) { waited = true; renderState(); } }, 1500);
  }

  // Der WebSocket ist der schnelle Weg. Lässt ein Gerät oder Netz ihn nicht zu, geht es über normale Anfragen weiter.
  function connect() {
    var socket, heard = false, over = false;
    function gone() {
      if (over) return;
      over = true; clearTimeout(late);
      if (ws === socket) ws = null;
      if (!polling) { if (heard) lose(); startPolling(); }
      setTimeout(connect, heard ? 1500 : 15000);
    }
    var late = setTimeout(function () { gone(); if (socket) socket.close(); }, 4000);
    try { socket = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/bedienung/ws"); }
    catch (e) { gone(); return; }
    socket.onclose = gone;
    socket.onmessage = function (ev) {
      if (over) return;
      if (!heard) {
        if (polling && (sending || queue.length || holding())) { socket.close(); return; }   // nicht mitten im Bedienen wechseln
        heard = true; clearTimeout(late); ws = socket; polling = false; clearTimeout(pollTimer);
        connected = true; waited = false; picked = {};
      }
      receive(JSON.parse(ev.data));
    };
  }

  var polling = false, sending = null, queue = [], pollTimer, number = 0;
  var client = Math.random().toString(36).slice(2, 12);
  function holding() {
    for (var k in busy) if (busy[k] === Infinity) return true;
    return !!stage.querySelector(".down");
  }
  function startPolling() { polling = true; poll(); }
  function poll() {
    if (sending || !polling) return;
    clearTimeout(pollTimer);
    sending = { client: client, n: ++number, actions: queue }; queue = [];
    request(0);
  }
  function request(tries) {
    var x = new XMLHttpRequest(), done = false, job = sending;
    function finish(ok) {
      if (done) return;
      done = true; clearTimeout(limit);
      if (!ok) {
        if (connected) lose(); else if (!waited) lose();
        // Loslassen darf nicht verloren gehen: dieselbe Anfrage noch einmal, der Server führt sie nur einmal aus
        if (tries < 3 && job.actions.length) { setTimeout(function () { request(tries + 1); }, 500); return; }
        // Aufgegeben: unter neuer Kennung weiter, dann lässt der Server nach kurzer Zeit los, was die alte noch hält
        if (job.actions.length) { client += "x"; number = 0; }
        sending = null; pollTimer = setTimeout(poll, 2000); return;
      }
      sending = null;
      if (!polling) return;
      var m = JSON.parse(x.responseText);
      connected = true; waited = false;
      receive(m.page); receive(m.state);
      m.errors.forEach(function (t) { receive({ type: "error", text: t }); });
      job.actions.forEach(function (a) { if (a.color) receive({ type: "color_done", id: a.color.id }); });
      pollTimer = setTimeout(poll, 1000);
      if (queue.length) poll();
    }
    var limit = setTimeout(function () { finish(false); x.abort(); }, 5000);
    x.onreadystatechange = function () { if (x.readyState === 4) finish(x.status === 200); };
    x.open("POST", "/bedienung/http");
    x.setRequestHeader("Content-Type", "application/json");
    x.send(JSON.stringify(job));
  }

  // ---------------------------------------------------------------- Aufbau
  // Die Seite steht in der Adresse (#2), so lässt sich ein Tablet fest auf eine Seite stellen
  function wanted() {
    return page.pages.filter(function (s) { return String(s.id) === location.hash.slice(1); })[0] || page.pages[0];
  }
  var tabsText = "";
  function renderTabs() {
    var tabs = $("tabs"), several = page.pages.length > 1, text = JSON.stringify(page.pages.map(function (s) { return [s.id, s.name]; }));
    mark(document.querySelector("header"), "tabbed", several);
    $("tabbar").hidden = !several;
    if (text !== tabsText) {                   // sonst stehen lassen, damit der Balken beim Wechseln nicht springt
      tabsText = text; tabs.textContent = "";
      page.pages.forEach(function (s) {
        var b = add(tabs, "button", s.name);
        b.setAttribute("data-page", s.id);
        b.addEventListener("click", function () { location.hash = s.id; });
      });
    }
    Array.prototype.forEach.call(tabs.children, function (b) {
      if (b.getAttribute("data-page") === String(current.id)) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
  }
  function showTab() {                         // aktive Seite ins Bild holen, daneben bleibt ein Stück des Nachbarn sichtbar
    var tabs = $("tabs"), b = tabs.querySelector("[aria-current]"), peek = 56;
    if (!b) return;
    var left = b.offsetLeft - peek, right = b.offsetLeft + b.offsetWidth + peek - tabs.clientWidth;
    if (tabs.scrollLeft > left) tabs.scrollLeft = left; else if (tabs.scrollLeft < right) tabs.scrollLeft = Math.min(left, right);
    markEnds();
  }
  function markEnds() {                        // zeigt am Rand an, dass es dort weitergeht
    var tabs = $("tabs"), rest = tabs.scrollWidth - tabs.clientWidth - tabs.scrollLeft;
    mark($("tabbar"), "before", tabs.scrollLeft > 4); mark($("tabbar"), "after", rest > 4);
  }
  function renderPage() {
    current = wanted();
    document.title = page.title || "Licht";
    $("title").textContent = page.title || "Licht";
    $("helptext").textContent = page.help;
    $("device").textContent = deviceInfo();
    each(".down", function (n) { n.dispatchEvent(new Event("blur")); });   // gehaltene Tasten loslassen
    stage.textContent = ""; busy = {};
    stage.style.width = page.width + "px"; stage.style.height = page.height + "px";
    renderTabs();
    current.elements.forEach(function (e) {
      var n = PanelView.create(e, true);
      if (e.kind === "button") bindButton(n, e.id);
      if (e.kind === "fader") bindFader(n, e.id);
      if (e.kind === "color") bindColor(n, e.id);
      if (e.kind === "select") bindSelect(n, e.id);
      stage.appendChild(n);
    });
    $("empty").hidden = current.elements.length > 0;
    $("empty").textContent = "Auf " + (page.pages.length > 1 ? "der Seite „" + current.name + "“" : "dieser Seite") +
      " sind noch keine Tasten angelegt. Das geht in KellerLicht unter „Bedienseite“. (" + deviceInfo() + ")";
    fit();
    stage.setAttribute("data-ready", "");
    renderState();
  }
  function fit() {
    if (!page) return;
    showTab();
    var w = area.clientWidth, h = area.clientHeight, k = Math.min(w / page.width, h / page.height);
    stage.style.webkitTransform = stage.style.transform = "translate(" + (w - page.width * k) / 2 + "px, " + (h - page.height * k) / 2 + "px) scale(" + k + ")";
  }

  var shownWarnings = "[]";
  function renderState() {
    var lost = !connected && waited;
    var list = lost ? [{ text: "Keine Verbindung zur Lichtsteuerung.",
      hint: "Die Tasten gehen gerade nicht. Prüfe, ob dieses Gerät im richtigen WLAN ist. Die Seite verbindet sich von selbst wieder.", detail: "" }]
      : state.warnings;
    mark(stage, "lost", lost);
    each(".pe-button, .pe-fader, .pe-color, .pe-select", function (n) {
      var id = n.getAttribute("data-id"), s = state.elements[id]; if (!s) return;
      mark(n, "off", s.off);
      if (!n.classList.contains("pe-color")) PanelView.tint(n, s.color);
      if (n.classList.contains("pe-button")) {
        mark(n, "on", s.on);
        if (s.bpm !== undefined) PanelView.setTempo(n, s.bpm);
        if (s.on === undefined) n.removeAttribute("aria-pressed"); else n.setAttribute("aria-pressed", s.on);
      } else if (n.classList.contains("pe-select")) {
        mark(n, "on", s.on); n.querySelector("select").disabled = !!s.off;
        if (!isBusy(id)) PanelView.setChoice(n, s.value || "");
      } else if (!isBusy(id)) {
        if (n.classList.contains("pe-color")) { PanelView.setColor(n, s.value || null); PanelView.setColors(n, s.colors || [], s.fixed); } else PanelView.setValue(n, s.value || 0);
      }
    });
    if (JSON.stringify(list) !== shownWarnings) {
      $("warnings").textContent = "";
      list.forEach(function (w) { $("warnings").appendChild(warning(w)); });
      shownWarnings = JSON.stringify(list);
    }
    fit();
  }

  // ---------------------------------------------------------------- Tempo-Tasten blinken im Takt
  // Die Nachricht braucht unterwegs unterschiedlich lange. Die schnellste der letzten trifft die Serverzeit am besten.
  var clocks = [];
  function syncClock(now) {
    var d = now - Date.now();
    if (clocks.length && Math.abs(d - Math.max.apply(null, clocks)) > 2000) clocks = [];     // Neustart oder verstellte Uhr
    clocks = clocks.concat(d).slice(-6);
  }
  function isBeat(s, now) {
    if (!s || s.off || !s.bpm) return false;
    var period = 60000 / s.bpm;
    while (period < 333) period *= 2;          // höchstens dreimal je Sekunde, schnelleres Blinken kann Anfälle auslösen
    var x = (now - s.beat0) % period;
    return (x < 0 ? x + period : x) < Math.min(160, period * .4);
  }
  setInterval(function () {
    var now = Date.now() + Math.max.apply(null, clocks), lost = !connected && waited;
    each(".tempo", function (n) {
      var on = !lost && isBeat(state.elements[n.getAttribute("data-id")], now);
      if (on !== n.classList.contains("beat")) mark(n, "beat", on);
    });
  }, 30);

  function add(parent, tag, text) {
    var n = document.createElement(tag); n.textContent = text; parent.appendChild(n); return n;
  }
  function warning(w) {
    var box = document.createElement("div");
    box.className = "warning"; add(box, "b", w.text); add(box, "span", w.hint);
    if (w.detail) {
      var d = add(box, "details", "");
      add(d, "summary", "Technische Meldung"); add(d, "code", w.detail); d.addEventListener("toggle", fit);
    }
    return box;
  }
  var toastTimer;
  function toast(text) {
    $("toast").textContent = text; $("toast").hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { $("toast").hidden = true; }, 5000);
  }

  // ---------------------------------------------------------------- Bedienung
  // Ruft start(punkt), move(punkt) und end() für einen Finger oder die Maus auf. Safari vor 13 kennt keine Pointer Events.
  function drag(n, start, move, end) {
    if (window.PointerEvent) {
      n.addEventListener("pointerdown", function (ev) { if (ev.button === 0 && start(ev) !== false) n.setPointerCapture(ev.pointerId); });
      n.addEventListener("pointermove", function (ev) { if (n.hasPointerCapture(ev.pointerId)) move(ev); });
      ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (t) { n.addEventListener(t, end); });
      return;
    }
    var finger = null;
    function mine(ev) {
      for (var i = 0; i < ev.changedTouches.length; i++) if (ev.changedTouches[i].identifier === finger) return ev.changedTouches[i];
      return null;
    }
    n.addEventListener("touchstart", function (ev) {
      ev.preventDefault();                      // kein Scrollen, kein Zoom, keine nachgeahmten Mausklicks
      if (finger === null && start(ev.changedTouches[0]) !== false) finger = ev.changedTouches[0].identifier;
    });
    n.addEventListener("touchmove", function (ev) { ev.preventDefault(); var p = mine(ev); if (p) move(p); });
    ["touchend", "touchcancel"].forEach(function (t) {
      n.addEventListener(t, function (ev) { if (mine(ev)) { finger = null; end(); } });
    });
    n.addEventListener("mousedown", function (ev) {
      if (ev.button !== 0 || start(ev) === false) return;
      function up() { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); end(); }
      window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
    });
  }

  function bindButton(n, id) {
    var held = false, last = 0;
    function set(down) {
      if (down === held) return;
      held = down; mark(n, "down", down);
      var msg = { id: id, down: down };
      // Abstand zum vorigen Tippen, hier gemessen: Verzögerungen im WLAN verfälschen das Tempo sonst
      if (down) { var now = Date.now(); if (last) msg.gap = now - last; last = now; }
      send({ press: msg });
    }
    function release() { set(false); }
    function isKey(ev) { return ev.key === " " || ev.key === "Enter" || ev.keyCode === 32 || ev.keyCode === 13; }
    drag(n, function () { set(true); }, function () {}, release);
    n.addEventListener("blur", release);
    n.addEventListener("keydown", function (ev) { if (isKey(ev)) { ev.preventDefault(); set(true); } });
    n.addEventListener("keyup", function (ev) { if (isKey(ev)) release(); });
  }

  function bindFader(n, id) {
    var next = null, timer = null, value = 0;
    function flush() {
      if (next === null) { timer = null; return; }
      send({ fader: { id: id, value: next } }); next = null;
      timer = setTimeout(flush, 40);           // höchstens 25 Werte je Sekunde, der letzte kommt immer an
    }
    function set(v, until) {
      busy[id] = until;
      value = v; PanelView.setValue(n, v); next = v;
      if (timer === null) flush();
    }
    function touch(p) { if (n.classList.contains("off")) return false; set(PanelView.valueAt(n, p), Infinity); }
    drag(n, touch, touch, function () { if (busy[id]) { busy[id] = Date.now() + 400; setTimeout(renderState, 450); } });
    n.addEventListener("keydown", function (ev) {
      var step = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 }[ev.key];
      if (!step || n.classList.contains("off")) return;
      ev.preventDefault();
      var now = isBusy(id) ? value : (state.elements[id] || {}).value || 0;
      set(Math.max(n._range[0], Math.min(n._range[1], now + step * n._step)), Date.now() + 400); setTimeout(renderState, 450);
    });
  }

  function bindSelect(n, id) {
    n.querySelector("select").addEventListener("change", function (ev) {
      busy[id] = Date.now() + 1000; setTimeout(renderState, 1050);
      send({ select: { id: id, value: ev.target.value } });
      ev.target.blur();                        // sonst verschieben Pfeiltasten später unbemerkt die Auswahl
    });
  }

  function bindColor(n, id) {
    var next = null;
    function flush() {
      if (next === null) return;
      send({ color: next }); next = null;
      picked[id] = flush;                      // die nächste Farbe erst, wenn der Server diese übernommen hat
    }
    function set(spot, done) {
      busy[id] = done ? Date.now() + 600 : Infinity;
      next = { id: id, value: PanelView.setSpot(n, spot), done: done };
      if (!picked[id]) flush();
      if (done) setTimeout(renderState, 650);
    }
    function locked() { return n.classList.contains("off") || n.classList.contains("fixed"); }
    function touch(p) { if (locked()) return false; set(PanelView.spotAt(n, p), false); }
    drag(n, touch, touch, function () { if (busy[id] === Infinity) set(n._spot, true); });
    n.addEventListener("keydown", function (ev) {
      var d = { ArrowLeft: [-.02, 0], ArrowRight: [.02, 0], ArrowUp: [0, -.05], ArrowDown: [0, .05] }[ev.key];
      if (!d || locked()) return;
      ev.preventDefault();
      var spot = n._spot || [0, 0];
      set([(spot[0] + d[0] + 1) % 1, Math.max(0, Math.min(1, spot[1] + d[1]))], true);
    });
  }

  function showHelp(on) { $("help").hidden = !on; $("helpbtn").setAttribute("aria-expanded", on); fit(); }
  $("helpbtn").addEventListener("click", function () { showHelp($("help").hidden); });
  $("tabs").addEventListener("scroll", markEnds);
  $("tabs").addEventListener("wheel", function (ev) {       // mit dem Mausrad seitlich
    if (ev.deltaY && !ev.deltaX && this.scrollWidth > this.clientWidth) { ev.preventDefault(); this.scrollLeft += ev.deltaY; }
  });
  $("helpclose").addEventListener("click", function () { showHelp(false); $("helpbtn").focus(); });
  window.addEventListener("hashchange", function () { if (page) renderPage(); });
  document.addEventListener("keydown", function (ev) { if (ev.key === "Escape") showHelp(false); });
  document.addEventListener("contextmenu", function (ev) { ev.preventDefault(); });   // langes Drücken auf dem Handy
  // Kein Zoom mit zwei Fingern: Safari übergeht user-scalable=no und kennt touch-action erst ab iOS 13. Zwei Finger auf zwei
  // Reglern stört das nicht, deren Bewegung kommt trotzdem an.
  function noZoom(ev) { if (ev.cancelable !== false && (!ev.touches || ev.touches.length > 1)) ev.preventDefault(); }
  ["gesturestart", "gesturechange", "touchmove"].forEach(function (t) { document.addEventListener(t, noZoom, { passive: false }); });
  window.addEventListener("resize", fit);
  window.addEventListener("orientationchange", function () { setTimeout(fit, 300); });
  if (window.PANEL) { receive(PANEL.page); receive(PANEL.state); }      // sofort zeigen, die Verbindung kommt danach
  connect();
})();
