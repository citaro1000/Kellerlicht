"use strict";
// Zeichnet Buttons, Fader und Texte der Bedienseite. Benutzt von der Seite selbst (panel.js) und vom Designer.
// Läuft auch auf alten iPads und Handys: hier und in panel.js nur ES5 (tests/test_panel.py prüft das).

window.PanelView = (function () {
  var VARS = window.CSS && CSS.supports && CSS.supports("--a", "0");
  function rgb(c) { return [1, 3, 5].map(function (i) { return parseInt(c.slice(i, i + 2), 16); }); }
  function isWide(e) { return e.w > e.h; }

  function node(tag, cls) { var n = document.createElement(tag); if (cls) n.className = cls; return n; }
  function add(n) { for (var i = 1; i < arguments.length; i++) n.appendChild(arguments[i]); return n; }

  function create(e, live) {
    var n = node(live && e.kind === "button" ? "button" : "div", "pe pe-" + e.kind);
    n.setAttribute("data-id", e.id);
    if (e.kind === "line" || e.kind === "rect") { n.setAttribute("aria-hidden", "true"); shape(n, e); place(n, e); return n; }
    if (e.kind === "fader") {
      n._range = e.bpm || [0, 100]; n._unit = e.bpm ? " BPM" : " %"; n._step = e.bpm ? 1 : 5;      // Tempo-Fader bringen ihren Bereich in BPM mit
      var track = add(node("div", "ptrack"), node("div", "pfill"));
      if (isWide(e)) { add(n, node("span", "plabel"), node("span", "pval"), track); n.classList.add("wide"); }
      else add(n, node("span", "pval"), track, node("span", "plabel"));
      if (live) { n.tabIndex = 0; n.setAttribute("role", "slider"); n.setAttribute("aria-valuemin", n._range[0]); n.setAttribute("aria-valuemax", n._range[1]); }
    } else add(n, node("span", "plabel"));
    if (e.kind === "color") {
      var thumb = node("div", "pthumb");
      thumb.style.display = "none"; add(n, add(node("div", "pfield"), thumb), node("div", "pnow"));
      if (live) { n.tabIndex = 0; n.setAttribute("role", "slider"); n.setAttribute("aria-label", e.label); }
    }
    if (e.kind === "select") add(n, selectBox(e, live));
    n.querySelector(".plabel").textContent = e.label;
    if (live && e.kind === "fader") n.setAttribute("aria-label", e.label);
    var s = n.style;
    s.fontSize = e.size + "px";
    if (e.kind === "button" && e.h < e.size * 2.2 + 44) n.classList.add("low");           // zu flach für zwei Zeilen
    if (e.kind === "text") { if (e.color) s.color = e.color; s.textAlign = e.align; }
    else { n._own = e.color; tint(n, ""); }
    place(n, e);
    return n;
  }
  // Linie und Rechteck gliedern nur. Die Linie liegt mittig in ihrem Kasten, der im Designer zum Anfassen dient.
  function shape(n, e) {
    var color = e.color || "#777777", s = n.style;
    if (e.kind === "line") {
      var bar = node("div", "pbar"), b = bar.style, half = -e.stroke / 2 + "px";
      b.background = color;
      if (e.h > e.w) { b.top = b.bottom = 0; b.left = "50%"; b.width = e.stroke + "px"; b.marginLeft = half; }
      else { b.left = b.right = 0; b.top = "50%"; b.height = e.stroke + "px"; b.marginTop = half; }
      add(n, bar);
    } else if (e.stroke) s.border = e.stroke + "px solid " + color;
    else s.background = e.color ? "rgba(" + rgb(e.color).join(",") + ",.3)" : "#181818";      // gedämpft, damit Tasten darauf gut lesbar bleiben
  }
  function ink(c) { var p = rgb(c); return p[0] * .299 + p[1] * .587 + p[2] * .114 > 140 ? "#000000" : "#ffffff"; }      // Schrift auf der Farbe
  // Farbe eines Elements: die im Designer gewählte, sonst die Appearance seiner Sequenz. Ohne beide bleibt alles grau,
  // Lämpchen und Regler mittel, eine Taste an fast weiß.
  function tint(n, appearance) {
    var own = n._own || appearance || "", c = own || "#e8e8e8", idle = own || "#777777", text = ink(c), s = n.style;
    if (n._tint === own) return;
    n._tint = own;
    if (VARS) { s.setProperty("--c", c); s.setProperty("--idle", idle); s.setProperty("--ink", text); }
    else {                                    // ohne CSS-Variablen dieselben Farben als eigene Regeln
      var me = '.pe[data-id="' + n.getAttribute("data-id") + '"]', rules = n.querySelector("style") || add(n, node("style")).lastChild;
      rules.textContent = n.classList.contains("pe-select") ? me + ".on .pbox{background:" + c + ";color:" + text + "}" + me + ".on .pbox:after{border-top-color:" + text + "}" : me + ".on," + me + ".beat{background:" + c + ";color:" + text + "}" +
        me + ":after," + me + " .pfill{background-color:" + idle + "}";
    }
  }
  // Dropdown: auf der Seite eine echte Auswahlliste, die zeichnet jedes Gerät selbst. Im Designer nur ihr Bild.
  function selectBox(e, live) {
    var box = node("div", "pbox"), list = node(live ? "select" : "span", "pselect");
    if (live) {
      list.setAttribute("aria-label", e.label);
      e.options.forEach(function (o) { var i = node("option"); i.value = o[0]; i.textContent = o[1]; add(list, i);
        if (o[2]) { i.style.backgroundColor = o[2]; i.style.color = ink(o[2]); }      // Handys und Tablets zeichnen die offene Liste ohne Farben
      });
    } else list.textContent = (e.options[1] || e.options[0])[1];
    add(box, list);
    var colors = e.options.map(function (o) { return o[2]; }).filter(function (c, i, all) { return c && all.indexOf(c) === i; });
    if (colors.length) add(box, node("div", "pcolors")).lastChild.style.backgroundImage = stripes(colors);
    return box;
  }
  function stripes(colors) {
    return "linear-gradient(to right, " +
      colors.map(function (c, i) { return c + " " + 100 * i / colors.length + "%, " + c + " " + 100 * (i + 1) / colors.length + "%"; }).join(", ") + ")";
  }
  function setChoice(n, value) {
    var list = n.querySelector("select");
    if (list.value !== value) list.value = value;      // nur bei Änderung, sonst schließt sich bei manchen die offene Liste
  }
  function place(n, e) {
    n.style.left = e.x + "px"; n.style.top = e.y + "px"; n.style.width = e.w + "px"; n.style.height = e.h + "px";
  }
  function setValue(n, v) {
    var fill = n.querySelector(".pfill"), low = n._range[0], high = n._range[1], text = Math.round(v) + n._unit;
    var part = limit((v - low) / (high - low)) * 100 + "%";      // ein eingetipptes Tempo kann außerhalb des Bereichs liegen
    if (n.classList.contains("wide")) fill.style.width = part; else fill.style.height = part;
    n.querySelector(".pval").textContent = text;
    if (n.hasAttribute("role")) { n.setAttribute("aria-valuenow", Math.round(Math.max(low, Math.min(high, v)))); n.setAttribute("aria-valuetext", text); }
  }
  // Taste zum Eintippen des Tempos: zeigt unter dem Namen die BPM
  function setTempo(n, bpm) {
    var t = n.querySelector(".pval");
    if (!t) { t = node("span", "pval"); add(n, t); n.classList.add("tempo"); }
    t.textContent = Math.round(bpm) + " BPM";
  }
  // Wert an der Stelle, die der Finger berührt. Die Enden rasten ein.
  function valueAt(n, ev) {
    var r = n.querySelector(".ptrack").getBoundingClientRect();
    var v = n.classList.contains("wide") ? (ev.clientX - r.left) / r.width : (r.bottom - ev.clientY) / r.height;
    return v < .03 ? n._range[0] : v > .97 ? n._range[1] : Math.round(n._range[0] + v * (n._range[1] - n._range[0]));
  }

  // ---------------------------------------------------------------- Farbfeld
  // Ort im Feld [x = Farbton, y = Richtung Weiß, je 0 bis 1] <-> Farbe „#rrggbb“
  function limit(v) { return Math.max(0, Math.min(1, v)); }
  function spotColor(spot) {
    return "#" + [0, 4, 2].map(function (k) {
      var v = limit(Math.abs((k + spot[0] * 6) % 6 - 3) - 1);
      return ("0" + Math.round(255 * (v + (1 - v) * spot[1])).toString(16)).slice(-2);
    }).join("");
  }
  function colorSpot(color, old) {
    var c = rgb(color), r = c[0], g = c[1], b = c[2], max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    if (!max || !d) return [old ? old[0] : .5, 1];      // Weiß hat keinen Farbton
    var h = max === r ? (g - b) / d : max === g ? 2 + (b - r) / d : 4 + (r - g) / d;
    return [((h + 6) % 6) / 6, min / max];
  }
  function setSpot(n, spot) {
    var thumb = n.querySelector(".pthumb"), color = spotColor(spot);
    n._spot = spot; n._color = color;
    thumb.style.display = ""; thumb.style.left = spot[0] * 100 + "%"; thumb.style.top = spot[1] * 100 + "%";
    thumb.style.background = color;
    setColors(n, [color], false);
    if (n.hasAttribute("role")) { n.setAttribute("aria-valuetext", color); n.setAttribute("aria-valuenow", Math.round(spot[0] * 360)); }
    return color;
  }
  function setColor(n, color) {
    if (color === n._color) return;           // sonst spränge der Punkt bei Weiß auf einen anderen Farbton
    if (color) { setSpot(n, colorSpot(color, n._spot)); n._color = color; }
    else { n._color = color; n.querySelector(".pthumb").style.display = "none"; }
  }
  // Farben, die im Preset stehen: als Feld neben dem Namen, bei einem Farbfeld nur zum Anzeigen (fixed) auf der ganzen Fläche
  function setColors(n, colors, fixed) {
    var key = (fixed ? "fest " : "") + colors.join(" ");
    if (n._colors === key) return;
    n._colors = key;
    var now = n.querySelector(".pnow"), field = n.querySelector(".pfield"), paint = colors.length ? stripes(colors) : "";
    if (fixed) n.classList.add("fixed"); else n.classList.remove("fixed");
    now.style.display = colors.length && !fixed ? "" : "none"; now.style.backgroundImage = paint;
    field.style.background = fixed ? paint || "#2a2a2a" : "";
    if (n.hasAttribute("role")) { n.setAttribute("aria-disabled", !!fixed); n.setAttribute("aria-valuetext", colors.join(", ")); }
  }
  function spotAt(n, ev) {
    var r = n.querySelector(".pfield").getBoundingClientRect(), y = limit((ev.clientY - r.top) / r.height);
    return [limit((ev.clientX - r.left) / r.width), y < .04 ? 0 : y > .96 ? 1 : y];
  }
  return { create: create, place: place, tint: tint, setValue: setValue, setTempo: setTempo, setChoice: setChoice, valueAt: valueAt, isWide: isWide,
           setSpot: setSpot, setColor: setColor, setColors: setColors, spotAt: spotAt };
})();
