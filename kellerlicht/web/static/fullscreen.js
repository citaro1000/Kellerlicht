"use strict";
// Vollbild-Knopf, für die normale Oberfläche und die Bedienseite. Läuft auch auf alten Geräten: nur ES5.
// Kann der Browser kein Vollbild für Webseiten (iPhone, iPad vor iOS 12), bleibt der Knopf versteckt.

(function () {
  var root = document.documentElement, button = document.getElementById("fullbtn");
  // mit webkit davor: iPad vor iOS 16.4, Chrome vor 71
  var enter = root.requestFullscreen || root.webkitRequestFullscreen;
  var leave = document.exitFullscreen || document.webkitExitFullscreen;
  if (!enter || !leave || !(document.fullscreenEnabled || document.webkitFullscreenEnabled)) return;

  function active() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
  function show() {
    var on = active(), text = on ? "Vollbild beenden" : "Vollbild";
    button.title = text; button.setAttribute("aria-label", text);
    button.querySelector("path").setAttribute("d", on ? "M6 1v5H1M10 1v5h5M6 15v-5H1M10 15v-5h5" : "M1 6V1h5M15 6V1h-5M1 10v5h5M15 10v5h-5");
  }
  button.addEventListener("mousedown", function (ev) { ev.preventDefault(); });   // die Kommandozeile behält den Fokus
  button.addEventListener("click", function () { if (active()) leave.call(document); else enter.call(root); });
  // Esc, die Zurück-Taste oder Wischen beenden das Vollbild auch ohne den Knopf
  ["fullscreenchange", "webkitfullscreenchange"].forEach(function (t) { document.addEventListener(t, show); });
  show();
  button.hidden = false;
})();
