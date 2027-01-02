"""Bedienseite für Gäste: eigene Webseite mit Buttons, Fadern, Farbfeldern und Texten, ohne Einstellungen.

Gestaltet wird sie im Designer der Oberfläche (panel in show.json). Die Seite hat eine eigene
WebSocket-Verbindung, die nur die platzierten Elemente auslösen kann, keine Befehle.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from .engine import SpeedMaster, cue_text
from .parser import ParseError
from .qr import qr_rows
from .remote import from_internet
from .settings import lan_ip, networks
from .ui_objects import PANEL_HELP, PANEL_PASSIVE, PANEL_REFS, Panel, PanelElement, overwrites

if TYPE_CHECKING:
    from .server import App

log = logging.getLogger("kellerlicht.panel")
PAGE = "/bedienung"
CLOCK_EVERY = 10          # Sekunden, nach denen Seiten mit Tempo-Taste die Serverzeit neu bekommen
HTTP_TIMEOUT = 6          # so lange ohne Anfrage, dann gelten gehaltene Tasten eines Geräts ohne WebSocket als losgelassen
STARTING = ("wird gestartet", "wird gesucht")    # Ausgang ist gerade erst geöffnet, noch kein Fehler
OUTPUT_WARNINGS = {
    "usb": ("Das USB-DMX-Interface antwortet nicht.",
            "Die Lampen daran reagieren nicht. Prüfe, ob das USB-Kabel am Rechner und am Interface steckt."),
    "fx5": ("Das FX5-Interface antwortet nicht.",
            "Die Lampen daran reagieren nicht. Prüfe, ob das USB-Kabel am Rechner und am Interface steckt."),
    "sacn": ("Die Verbindung zu den Lampen über das Netzwerk ist gestört.",
             "Ein Teil der Lampen reagiert vielleicht nicht. Prüfe, ob Netzwerkkabel und WLAN verbunden sind."),
    "uart": ("Der DMX-Ausgang des Raspberry Pi ist gestört.",
             "Die Lampen daran reagieren nicht. Sag bitte der Person Bescheid, die das Licht betreut."),
}
HELP_COLOR = "\n\nAuf einem Farbfeld tippst du die gewünschte Farbe an. Sie wird gespeichert."
HELP_SPEED = "\n\nEin Regler mit „BPM“ stellt das Tempo ein. Je höher der Regler, desto schneller bewegt sich das Licht."
HELP_SELECT = "\n\nIn einer Auswahlliste tippst du an, was laufen soll. „Aus“ schaltet es wieder aus."
NO_OUTPUT = {"text": "Es ist kein Ausgang zu den Lampen eingeschaltet.",
             "hint": "Die Lampen reagieren nicht. Sag bitte der Person Bescheid, die das Licht betreut.", "detail": ""}


def stamp(state: str) -> str:
    return f'{{"now": {round(time.monotonic() * 1000)}, {state[1:]}'


def tap_gap(ms) -> float | None:
    """Abstand zum vorigen Tippen in Sekunden, wie ihn das Gerät gemessen hat. So stört die Laufzeit im WLAN nicht."""
    return None if ms is None else float(ms) / 1000.0


class PanelControl:
    def __init__(self, app: "App"):
        self.app = app
        # Verbindung -> gehaltene Tasten: Element -> Sequenz und Funktion
        self.clients: dict[web.WebSocketResponse, dict[int, tuple[int, str]]] = {}
        self._last: dict[str, str] = {}
        self._clock = 0.0          # wann zuletzt ein Zustand mit Serverzeit verschickt wurde
        # Geräte ohne WebSocket: Kennung -> [letzte Anfrage, gehaltene Tasten, letzte laufende Nummer]
        self.polling: dict[str, list] = {}

    # ------------------------------------------------------------ Anzeige
    def _label(self, e: PanelElement) -> str:
        if e.label or e.kind in PANEL_PASSIVE:
            return e.label
        show = self.app.show
        if e.action == "grandmaster":
            return "Helligkeit"
        if e.action == "alloff":
            return "Alles aus"
        if e.action == "command":
            return e.ref
        if e.kind == "button" and e.action == "preset":
            p = show.presets.get(tuple(map(int, e.source.split(".")))) if e.source else None
            return (p.label if p else "") or f"Preset {e.source}".strip()
        if e.action == "preset":
            p = show.presets.get((4, int(e.ref[2:]))) if e.ref else None
            return (p.label if p else "") or "Farbe"
        if e.action == "speed":
            return show.speed_info(int(e.ref))["label"] if e.ref else "Tempo"
        pool, name = {"sequence": (show.sequences, "Sequenz"), "macro": (show.macros, "Makro"),
                      "group": (show.groups, "Gruppe")}[e.action]
        obj = pool.get(int(e.ref)) if e.ref else None
        if obj and e.start_cue in getattr(obj, "cues", ()):        # mehrere Tasten derselben Sequenz heißen wie ihre Cue
            return obj.cues[e.start_cue].label or f"Cue {e.cue}"
        return (obj.label if obj else "") or f"{name} {e.ref}".strip()

    def _usable(self, e: PanelElement) -> bool:
        show = self.app.show
        if e.action == "sequence":
            s = show.sequences.get(int(e.ref)) if e.ref else None
            return s is not None and bool(s.cues) and (e.start_cue in s.cues if e.start_cue is not None
                                                       else e.kind != "button" or e.function != "goto")
        if e.action == "macro":
            return bool(e.ref) and int(e.ref) in show.macros
        if e.action == "group":
            return bool(e.ref) and int(e.ref) in show.groups
        if e.kind == "button" and e.action == "preset":
            return overwrites(e.source, e.ref) and tuple(map(int, e.source.split("."))) in show.presets
        if e.action == "preset":
            return bool(e.ref) and (self._pickable(e) or bool(show.preset_colors(int(e.ref[2:]))))
        if e.action == "speed":
            return bool(e.ref)
        return e.action != "command" or bool(e.ref.strip())

    def _pickable(self, e: PanelElement) -> bool:
        return not e.readonly and self.app.show.can_pick_color(int(e.ref[2:]))

    def _options(self, e: PanelElement) -> dict:
        """Auswahl eines Dropdowns: [Cue, Name]. Der leere Wert schaltet aus."""
        if e.kind != "select":
            return {}
        s = self.app.show.sequences.get(int(e.ref)) if e.ref else None
        hidden = self.app.show.off_cues(s) if s else []
        cues = [[cue_text(n), s.cues[n].label or f"Cue {cue_text(n)}", s.cues[n].color] for n in s.ordered() if n not in hidden] if s else []
        return {"options": [["", "Aus", ""], *cues]}

    def _color(self, e: PanelElement) -> str:
        """Ohne eigene Farbe zeigt ein Element die Appearance seiner festen Cue oder seiner Sequenz.
        Überschreibt es ein Color-Preset, zeigt es die Farbe, die es hineinschreibt."""
        if e.kind == "button" and e.action == "preset" and e.source.startswith("4.") and not e.color:
            colors = self.app.show.preset_colors(int(e.source[2:]))
            return colors[0] if len(colors) == 1 else ""
        s = self.app.show.sequences.get(int(e.ref)) if e.ref and e.action == "sequence" and not e.color else None
        if s is None:
            return ""
        return s.cues[e.start_cue].color or s.color if e.start_cue in s.cues else self.app.show.shown_color(s)

    def _element_state(self, e: PanelElement) -> dict:
        color = self._color(e)
        return {**self._value(e), **({"color": color} if color else {})}

    def _value(self, e: PanelElement) -> dict:
        if not self._usable(e):
            return {"off": True, **({"fixed": True} if e.readonly else {})}
        show = self.app.show
        if e.action == "grandmaster":
            return {"value": round(show.grandmaster)}
        if e.action == "group":
            return {"value": round(show.groups[int(e.ref)].master)}
        if e.kind == "button" and e.action == "preset" and not e.feedback:
            return {"on": show.preset_holds(e.source, e.ref)}
        if e.kind != "button" and e.action == "preset":
            colors = show.preset_colors(int(e.ref[2:]))
            # Der Punkt im Feld steht nur für eine eindeutige Farbe
            return {"value": colors[0] if len(colors) == 1 else None, "colors": colors, **({} if self._pickable(e) else {"fixed": True})}
        if e.action == "speed" and e.kind == "fader":
            return {"value": round(show.speed_info(int(e.ref))["bpm"])}
        if e.action == "speed":
            # beat0: Serverzeit eines Schlags in ms. Ändert sich nur mit dem Tempo, die Seite rechnet von dort weiter.
            m = show.speed_masters.get(int(e.ref)) or SpeedMaster(int(e.ref))
            return {"bpm": m.bpm, "beat0": round((m.since - m.beat * 60 / m.bpm) * 1000) if m.bpm else 0}
        if e.kind == "button":
            if not e.feedback and e.start_cue is not None:
                return {"on": show.shown_cue(show.sequences[int(e.ref)]) == e.start_cue}
            seq, _, cue = (e.feedback or (e.ref if e.action == "sequence" else "")).partition(":")
            if not seq:
                return {}
            s = show.sequences.get(int(seq))
            return {"on": s is not None and (on := show.shown_cue(s)) is not None and (not cue or on == float(cue))}
        s = show.sequences[int(e.ref)]
        if e.kind == "select":
            on = show.shown_cue(s)
            return {"on": on is not None, "value": "" if on is None else cue_text(on)}
        return {"value": 0 if e.autostart and s.current is None else round(s.master)}

    def warnings(self) -> list[dict]:
        status = self.app.output_status()
        if not any(status.values()):
            return [NO_OUTPUT]
        return [{"text": OUTPUT_WARNINGS[k][0], "hint": OUTPUT_WARNINGS[k][1], "detail": s["text"]}
                for k, s in status.items() if s and not s["ok"] and s["text"] not in STARTING]

    def messages(self) -> dict[str, str]:
        p = self.app.show.panel
        keep = ("id", "kind", "x", "y", "w", "h", "color", "size", "align", "stroke")
        page = {"type": "page", "title": p.title, "help": p.help.strip() or PANEL_HELP + "".join(
                    text for text, used in ((HELP_COLOR, lambda e: e.kind == "color" and not e.readonly), (HELP_SELECT, lambda e: e.kind == "select"),
                                            (HELP_SPEED, lambda e: e.kind == "fader" and e.action == "speed")) if any(map(used, p.elements))),
                "width": p.width, "height": p.height,
                "version": self.app.updater.build.get("version") or "",
                "pages": [{"id": s.id, "name": s.name or f"Seite {i}", "elements":
                           [{**{k: getattr(e, k) for k in keep}, "label": self._label(e), **self._options(e),
                            **({"bpm": [e.low, e.high]} if e.kind == "fader" and e.action == "speed" else {})} for e in s.elements]}
                          for i, s in enumerate(p.pages, 1)]}
        state = {"type": "state", "warnings": self.warnings(),
                 "elements": {e.id: self._element_state(e) for e in p.elements if e.kind not in PANEL_PASSIVE}}
        return {"page": json.dumps(page), "state": json.dumps(state)}

    def stamped(self) -> dict[str, str]:
        """Wie messages(), mit der Serverzeit im Zustand: So blinken alle Geräte im selben Takt."""
        m = self.messages()
        return {"page": m["page"], "state": stamp(m["state"])}

    async def update(self) -> None:
        """Schickt den offenen Seiten, was sich geändert hat."""
        for key, (seen, held, _) in list(self.polling.items()):
            if time.monotonic() - seen > HTTP_TIMEOUT:
                for number in list(held):
                    self._release(held, number)
                del self.polling[key]
        if not self.clients:
            return
        new = self.messages()
        changed = {k: m for k, m in new.items() if self._last.get(k) != m}
        self._last = new
        if '"beat0"' in new["state"] and time.monotonic() - self._clock > CLOCK_EVERY:    # Uhren laufen auseinander
            changed["state"] = new["state"]
        if "state" in changed:
            self._clock = time.monotonic()
        for ws in list(self.clients):
            try:
                for k, m in changed.items():
                    await ws.send_str(stamp(m) if k == "state" else m)
            except ConnectionError:
                pass                       # räumt ws_handler auf

    # ------------------------------------------------------------ Bedienung
    def show_replaced(self) -> None:
        """Loslassen darf nicht auf eine gleich nummerierte Sequenz der neuen Show wirken."""
        for held in [*self.clients.values(), *(p[1] for p in self.polling.values())]:
            held.clear()

    def _element(self, number, kind: str) -> PanelElement | None:
        return next((e for e in self.app.show.panel.elements if e.id == number and e.kind == kind), None)

    def _release(self, held: dict, number) -> None:
        action = held.pop(number, None)
        if action and action[0] in self.app.show.sequences:
            self.app.show.press_sequence(*action, False)

    async def _press(self, held: dict, number, down: bool, gap: float | None = None) -> None:
        if not down:
            self._release(held, number)
            return
        e = self._element(number, "button")
        if e is None or number in held:
            return
        if not self._usable(e):
            raise ParseError("Die Taste ist nicht belegt")
        if e.action == "speed":
            self.app.show.speed(int(e.ref)).tap(gap)
            return
        if e.action == "preset":
            self.app.show.overwrite_preset(e.source, e.ref)
            self._run_extras(e)
            return
        if e.action != "sequence":
            line = {"macro": f"Macro {e.ref}", "command": e.ref, "alloff": "Off"}[e.action]
            entry = await self.app.run_command(line)
            if not entry["ok"]:
                raise ParseError(entry["msg"])
            self._run_extras(e)
            return
        show, seq = self.app.show, int(e.ref)
        others = set()                     # diese Sequenzen blendet die Taste beim Einschalten aus
        if e.function in ("go", "toggle", "top", "goto"):
            if e.solo:
                others = {int(b.ref) for b in show.panel.elements
                          if b.kind == "button" and b.action == "sequence" and b.ref}
            others -= {int(x["ref"]) for x in e.extras if x["function"] != "preset"}
            others |= {int(x["ref"]) for x in e.extras if x["function"] == "off"}
        if e.function in ("temp", "flash", "swap"):
            held[number] = seq, e.function
            msg = show.press_sequence(seq, e.function, True)
        elif others:
            msg = show.press_solo(seq, e.function, others, e.start_cue)
        elif e.start_cue is not None:
            msg = show.press_cue(seq, e.function, e.start_cue)
        else:
            msg = show.press_sequence(seq, e.function, True)
        if e.function != "toggle" or show.shown_cue(show.sequences[seq]) is not None:    # nicht beim Ausschalten
            self._run_extras(e)
        if msg:
            await self.app.broadcast({"type": "result", "cmd": f"Bedienseite {self._label(e)}", "ok": True, "msg": msg})

    def _run_extras(self, e: PanelElement) -> None:
        """Weitere Sequenzen, die der Button beim Drücken schaltet, und Presets, die er überschreibt. Gelöschte und leere werden übergangen."""
        show = self.app.show
        for x in e.extras:
            if x["function"] == "preset":
                if x["ref"] and tuple(map(int, x["source"].split("."))) in show.presets:
                    show.overwrite_preset(x["source"], x["ref"])
                continue
            number, fn = int(x["ref"]), x["function"]
            s = show.sequences.get(number)
            if s is None or not s.cues or e.action == "sequence" and x["ref"] == e.ref:
                continue
            if fn == "off":
                show.choose_cue(number, None)
                continue
            if fn == "goto":
                if float(x["cue"]) in s.cues:
                    show.choose_cue(number, float(x["cue"]))
                continue
            if fn == "on":
                if show.shown_cue(s) is not None:
                    continue
                fn = "go"
            show.press_sequence(number, fn, True)

    def _fade(self, number, value) -> None:
        e = self._element(number, "fader")
        value = float(value)
        if e is None or not math.isfinite(value) or not self._usable(e):
            return
        show = self.app.show
        if e.action == "speed":
            show.speed(int(e.ref)).set_bpm(max(e.low, min(e.high, value)))
            return
        value = max(0.0, min(100.0, value))
        if e.action == "grandmaster":
            show.grandmaster = value
        elif e.action == "group":
            show.groups[int(e.ref)].master = value
        elif e.autostart:
            show.fade_sequence(int(e.ref), value)
        else:
            show.sequences[int(e.ref)].master = value

    async def _choose(self, number, value) -> None:
        e = self._element(number, "select")
        if e is None:
            return
        if not self._usable(e):
            raise ParseError("Die Auswahl ist nicht belegt")
        if value not in [o[0] for o in self._options(e)["options"]]:
            raise ParseError("Diese Auswahl gibt es nicht mehr")
        msg = self.app.show.choose_cue(int(e.ref), float(value) if value else None)
        await self.app.broadcast({"type": "result", "cmd": f"Bedienseite {self._label(e)}", "ok": True, "msg": msg})

    def _pick(self, number, color, done: bool) -> None:
        e = self._element(number, "color")
        if e is None or not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            return
        if not self._usable(e):
            raise ParseError("Das Farbfeld ist nicht belegt")
        if not self._pickable(e):
            raise ParseError("Dieses Farbfeld zeigt die Farbe nur an")
        self.app.show.set_preset_color(int(e.ref[2:]), color)
        if done:                           # beim Ziehen nicht jede Zwischenfarbe auf die Karte schreiben
            self.app.show.save()

    async def _act(self, held: dict, req: dict) -> None:
        if "press" in req:
            await self._press(held, req["press"]["id"], bool(req["press"]["down"]), tap_gap(req["press"].get("gap")))
        elif "fader" in req:
            self._fade(req["fader"]["id"], req["fader"]["value"])
        elif "select" in req:
            await self._choose(req["select"]["id"], req["select"]["value"])
        elif "color" in req:
            self._pick(req["color"]["id"], req["color"]["value"], bool(req["color"].get("done")))

    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        # Ohne Kompression: Safari in iOS 15 bricht daran ab (bugs.webkit.org 228296)
        ws = web.WebSocketResponse(heartbeat=10, compress=False)
        await ws.prepare(request)
        held = self.clients[ws] = {}
        try:
            for m in self.stamped().values():
                await ws.send_str(m)
            await self.update()
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    req = json.loads(msg.data)
                    try:
                        await self._act(held, req)
                    finally:               # die Seite schickt die nächste Farbe erst nach dieser Antwort
                        if "color" in req:
                            await ws.send_str(json.dumps({"type": "color_done", "id": req["color"]["id"]}))
                except ParseError as e:
                    await ws.send_str(json.dumps({"type": "error", "text": str(e)}))
                except (ValueError, TypeError, KeyError) as e:
                    log.warning("Ungültige Nachricht der Bedienseite: %s", e)
                await self.update()
        except ConnectionError:
            pass
        finally:
            for number in list(held):      # Handy weg, während eine Taste gehalten wird: nichts bleibt hängen
                self._release(held, number)
            self.clients.pop(ws, None)
        return ws

    # ------------------------------------------------------------ HTTP
    def register(self, app: web.Application) -> None:
        app.router.add_get(PAGE, self.page)
        app.router.add_get(PAGE + "/ws", self.ws_handler)
        app.router.add_post(PAGE + "/http", self.http_handler)
        app.router.add_put("/api/panel", self.api_put)
        app.router.add_get("/api/panel/qr", self.api_qr)
        app.router.add_get("/api/presets/{ref}/cues", self.api_preset_cues)
        app.router.add_post("/api/presets/{ref}/cues", self.api_preset_cues)

    async def page(self, request: web.Request) -> web.Response:
        """Die Elemente stehen schon in der Seite: So sind sie auch ohne WebSocket sofort zu sehen."""
        log.info("Bedienseite geöffnet: %s, %s", request.remote, request.headers.get("User-Agent", "")[:300])
        res = self.app.html_page("panel.html")
        m = self.stamped()
        data = f'{{"page": {m["page"]}, "state": {m["state"]}}}'.replace("<", "\\u003c")    # kein </script> aus Beschriftungen
        res.text = res.text.replace("/*DATEN*/null", data)
        return res

    async def api_qr(self, request: web.Request) -> web.Response:
        """Adressen der Bedienseite als QR-Code. `origin` ist die Adresse, unter der das anfragende Gerät KellerLicht sieht."""
        m = re.fullmatch(r"(https?)://(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(:\d{1,5})?", request.query.get("origin", ""))
        if m is None:
            return self.app._bad("Adresse erwartet")
        scheme, host, port = m[1], m[2], m[3] or ""
        remote = from_internet(request) or bool(request.get("remote"))
        hosts = [] if re.fullmatch(r"localhost|127\.[\d.]+|\[::1\]", host) else [host]   # localhost führt am Tablet ins Leere
        if not remote:                     # von außen gehen die Adressen im Heimnetz niemanden etwas an
            own, found = await asyncio.gather(asyncio.to_thread(lan_ip), asyncio.to_thread(networks))
            ips = [n["ip"] for n in found if not n["ip"].startswith("169.254.")]
            hosts += sorted(ips, key=lambda ip: ip != own)
        res = []
        for h in dict.fromkeys(hosts):
            url = f"{scheme}://{h}{port}{PAGE}"
            try:
                res.append({"url": url, "rows": qr_rows(url)})
            except ValueError:             # ungewöhnlich langer Name: die Adresse steht trotzdem da
                res.append({"url": url, "rows": []})
        return web.json_response({"ok": True, "addresses": res, "remote": remote}, headers={"Cache-Control": "no-store"})

    async def http_handler(self, request: web.Request) -> web.Response:
        """Ersatz für den WebSocket, wenn ein Gerät oder Netz ihn nicht zulässt. Nimmt Bedienungen an und antwortet mit dem Stand."""
        errors = []
        try:
            req = await request.json()
            key, number = str(req["client"])[:40], int(req["n"])
            actions = req["actions"]
            if not isinstance(actions, list):
                raise TypeError("actions")
        except (ValueError, TypeError, KeyError) as e:
            return self.app._bad(f"Ungültige Anfrage: {e}")
        if key not in self.polling and len(self.polling) >= 200:
            return self.app._bad("Zu viele Geräte")
        client = self.polling.setdefault(key, [0.0, {}, 0])
        client[0] = time.monotonic()
        if number > client[2]:             # dieselbe Anfrage kann nach einer Störung noch einmal kommen
            client[2] = number
            for a in actions[:100]:
                try:
                    await self._act(client[1], a)
                except ParseError as e:
                    errors.append(str(e))
                except (ValueError, TypeError, KeyError) as e:
                    log.warning("Ungültige Nachricht der Bedienseite: %s", e)
        await self.update()
        m = self.stamped()
        return web.Response(text=f'{{"page": {m["page"]}, "state": {m["state"]}, "errors": {json.dumps(errors)}}}',
                            content_type="application/json", headers={"Cache-Control": "no-store"})

    async def api_preset_cues(self, request: web.Request) -> web.Response:
        """GET zählt die Cues, die dem Preset folgen. POST verknüpft auch die mit gleichen Farben."""
        ref = request.match_info["ref"]
        if not re.fullmatch(PANEL_REFS["preset"], ref):
            return self.app._bad("Color-Preset erwartet, z. B. 4.1")
        link = request.method == "POST"
        res = self.app.show.preset_cues((4, int(ref[2:])), link)
        if link:
            self.app.show.save()
        return web.json_response({"ok": True, **res})

    async def api_put(self, request: web.Request) -> web.Response:
        try:
            self.app.show.panel = Panel.from_dict(await request.json())
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            return self.app._bad(f"Bedienseite ungültig: {e}")
        return await self.app._ui_changed()
