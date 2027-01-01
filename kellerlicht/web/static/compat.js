"use strict";
// Ergänzt, was alten Tablet-Browsern fehlt (ab iOS 10.3 und Chrome 57). Aktuelle Browser merken davon nichts.
// Diese Datei bleibt in altem JavaScript (ES5), damit sie überall läuft. Sie muss vor allen anderen Skripten laden.
// Neue Schreibweisen (??, ?., catch ohne Klammer, {...objekt}) lassen sich nicht ergänzen: in den Skripten nicht benutzen.

(function () {
  var root = document.documentElement;

  // ---------------------------------------------------------------- Zu alt: sagen statt leer bleiben
  var modern = true;
  try { new Function("async () => { const [a, ...b] = [1]; }"); } catch (e) { modern = false; }
  if (!modern || !window.CSS || !CSS.supports || !CSS.supports("display", "grid")) {
    document.addEventListener("DOMContentLoaded", function () {
      var p = document.createElement("p");
      p.textContent = "Dieser Browser ist zu alt für KellerLicht. Nötig ist mindestens iOS 10.3 oder Chrome 57.";
      p.style.cssText = "position:fixed;top:0;left:0;right:0;margin:0;padding:16px;background:#ffb400;color:#000;font-size:18px;z-index:99";
      document.body.appendChild(p);
    });
    return;
  }

  // ---------------------------------------------------------------- Fehlende Funktionen
  function add(proto, name, fn) {
    if (!proto[name]) Object.defineProperty(proto, name, { value: fn, configurable: true, writable: true });
  }
  function replaceChildren() {
    while (this.firstChild) this.removeChild(this.firstChild);
    this.append.apply(this, arguments);
  }
  add(Element.prototype, "replaceChildren", replaceChildren);
  add(DocumentFragment.prototype, "replaceChildren", replaceChildren);
  add(Array.prototype, "flat", function (depth) {
    var d = depth === undefined ? 1 : depth;
    return this.reduce(function (out, x) { return out.concat(Array.isArray(x) && d > 1 ? x.flat(d - 1) : d > 0 ? x : [x]); }, []);
  });
  add(Array.prototype, "flatMap", function (fn, self) { return this.map(fn, self).flat(); });
  add(String.prototype, "trimStart", function () { return this.replace(/^\s+/, ""); });
  add(String.prototype, "trimEnd", function () { return this.replace(/\s+$/, ""); });
  add(Object, "fromEntries", function (list) {
    var out = {};
    Array.from(list).forEach(function (e) { out[e[0]] = e[1]; });
    return out;
  });

  // ---------------------------------------------------------------- Abstände in Flexboxen (für compat.css)
  var box = document.createElement("div");
  box.style.cssText = "display:flex;flex-direction:column;row-gap:1px;position:absolute;visibility:hidden";
  box.appendChild(document.createElement("div")); box.appendChild(document.createElement("div"));
  root.appendChild(box);
  if (box.scrollHeight !== 1) root.classList.add("no-flexgap");
  root.removeChild(box);

  // ---------------------------------------------------------------- Pointer-Events (fehlen vor iOS 13)
  if (window.PointerEvent) return;
  var held = {};          // pointerId -> Element, das den Zeiger festhält
  var prevented = {};     // pointerId -> pointerdown wurde mit preventDefault() beantwortet
  var lastTouch = 0;
  var quiet = { capture: true, passive: false };

  Element.prototype.setPointerCapture = function (id) { held[id] = this; };
  Element.prototype.releasePointerCapture = function (id) { if (held[id] === this) delete held[id]; };
  Element.prototype.hasPointerCapture = function (id) { return held[id] === this; };

  function fire(type, id, kind, src, ev, target) {
    var e = document.createEvent("Event");
    e.initEvent(type, true, type !== "pointercancel");
    var values = { pointerId: id, pointerType: kind, isPrimary: true, button: type === "pointermove" ? -1 : ev.button || 0,
                   buttons: type === "pointerdown" || type === "pointermove" ? 1 : 0,
                   clientX: src.clientX, clientY: src.clientY, pageX: src.pageX, pageY: src.pageY,
                   screenX: src.screenX, screenY: src.screenY,
                   shiftKey: ev.shiftKey, ctrlKey: ev.ctrlKey, altKey: ev.altKey, metaKey: ev.metaKey };
    Object.keys(values).forEach(function (k) { Object.defineProperty(e, k, { value: values[k] }); });
    return !(held[id] || target).dispatchEvent(e);
  }

  function release(id, kind, src, ev) {     // wie im echten Browser: das haltende Element erfährt, dass der Zeiger weg ist
    var node = held[id];
    delete held[id];
    if (node) fire("lostpointercapture", id, kind, src, ev, node);
  }

  function onTouch(type) {
    return function (ev) {
      lastTouch = Date.now();
      Array.from(ev.changedTouches).forEach(function (t) {
        var id = t.identifier + 2;      // 1 ist die Maus
        if (type === "pointerdown") { delete held[id]; prevented[id] = fire(type, id, "touch", t, ev, t.target); return; }
        // Gehaltene Tasten, Encoder und Kacheln: Seite nicht mitscrollen. iOS kennt touch-action:none noch nicht.
        if (type === "pointermove" && held[id] && ev.cancelable) ev.preventDefault();
        fire(type, id, "touch", t, ev, t.target);
        if (type === "pointermove") return;
        if (prevented[id] && ev.cancelable) ev.preventDefault();   // sonst trifft der Klick danach einen neuen Dialog
        delete prevented[id]; release(id, "touch", t, ev);
      });
    };
  }
  document.addEventListener("touchstart", onTouch("pointerdown"), quiet);
  document.addEventListener("touchmove", onTouch("pointermove"), quiet);
  document.addEventListener("touchend", onTouch("pointerup"), quiet);
  document.addEventListener("touchcancel", onTouch("pointercancel"), quiet);

  [["mousedown", "pointerdown"], ["mousemove", "pointermove"], ["mouseup", "pointerup"]].forEach(function (m) {
    document.addEventListener(m[0], function (ev) {
      if (Date.now() - lastTouch < 1000) return;       // nach einer Berührung nachgereichte Mausereignisse
      fire(m[1], 1, "mouse", ev, ev, ev.target);
      if (m[1] === "pointerup") release(1, "mouse", ev, ev);
    }, true);
  });

  // Doppeltippen: iOS meldet vor Version 13 kein dblclick
  var tap = { time: 0, target: null }, own = 0;
  document.addEventListener("click", function (ev) {
    var now = Date.now(), twice = tap.target === ev.target && now - tap.time < 500 && now - lastTouch < 1000;
    tap = { time: twice ? 0 : now, target: twice ? null : ev.target };
    if (!twice) return;
    var e = document.createEvent("Event"); e.initEvent("dblclick", true, true);
    own = now; ev.target.dispatchEvent(e);
  });
  document.addEventListener("dblclick", function (ev) {  // kann der Browser es doch selbst, zählt nur eines
    if (ev.isTrusted && Date.now() - own < 500) ev.stopImmediatePropagation();
  }, true);
})();
