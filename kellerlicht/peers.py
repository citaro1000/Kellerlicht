"""Andere Rechner mit KellerLicht im Heimnetz finden und Shows mit ihnen austauschen."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import uuid
from pathlib import Path

import aiohttp

from .settings import networks
from .shows import MAX_BYTES, SUFFIX, ShowError

log = logging.getLogger("kellerlicht")
QUERY = b"KellerLicht?"
_ADDRESS = re.compile(r"([A-Za-z0-9_][A-Za-z0-9_.\-]*)(?::(\d{1,5}))?")


def normalize_address(text: str) -> str:
    """'http://kellerpi/' -> 'kellerpi:8080'"""
    text = re.sub(r"^https?://", "", str(text).strip()).split("/")[0]
    m = _ADDRESS.fullmatch(text)
    if not m or not 0 < int(m[2] or 8080) < 65536:
        raise ShowError("Adresse bitte so angeben: 192.168.1.20 oder 192.168.1.20:8080")
    return f"{m[1].lower()}:{int(m[2] or 8080)}"


class _Responder(asyncio.DatagramProtocol):
    def __init__(self, answer: bytes):
        self.answer = answer

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data == QUERY:
            self.transport.sendto(self.answer, addr)


class _Collector(asyncio.DatagramProtocol):
    def __init__(self, own_id: str):
        self.own_id, self.found = own_id, {}

    def datagram_received(self, data, addr):
        try:
            d = json.loads(data)
            if d["app"] == "kellerlicht" and d["id"] != self.own_id:
                self.found[d["id"]] = {"name": str(d["name"])[:60], "address": f"{addr[0]}:{int(d['port'])}"}
        except (ValueError, KeyError, TypeError):
            pass


class Peers:
    def __init__(self, cfg: dict, http_port: int, file: Path):
        self.enabled = cfg["discovery"]
        self.port = cfg["discovery_port"]
        self.name = cfg["name"] or socket.gethostname()
        self.http_port = http_port
        self.file = file                            # von Hand eingetragene Adressen
        self.id = uuid.uuid4().hex
        self._transport = None

    # ------------------------------------------------------------ Suche per Broadcast
    async def start(self) -> None:
        if not self.enabled:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setblocking(False)
            sock.bind(("", self.port))
        except OSError as e:
            sock.close()
            log.warning("Dieser Rechner ist im Netzwerk nicht auffindbar: %s", e)
            return
        answer = json.dumps({"app": "kellerlicht", "id": self.id, "name": self.name, "port": self.http_port}).encode()
        self._transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Responder(answer), sock=sock)

    def stop(self) -> None:
        if self._transport:
            self._transport.close()

    async def discover(self, seconds: float = 1.0) -> list[dict]:
        if not self.enabled:
            return []
        loop = asyncio.get_running_loop()
        collector = _Collector(self.id)
        transports = []
        # je Netzwerkkarte einmal fragen, sonst sucht ein PC mit LAN und WLAN nur in einem der Netze
        for ip in [n["ip"] for n in await asyncio.to_thread(networks)] or [""]:
            try:
                t, _ = await loop.create_datagram_endpoint(
                    lambda: collector, local_addr=(ip or "0.0.0.0", 0), allow_broadcast=True)
            except OSError:
                continue
            transports.append((t, ["255.255.255.255"] + ([ip.rpartition(".")[0] + ".255"] if ip else [])))
        try:
            for _ in range(2):                      # UDP kann verloren gehen
                for t, targets in transports:
                    for target in targets:
                        t.sendto(QUERY, (target, self.port))
                await asyncio.sleep(seconds / 2)
        finally:
            for t, _ in transports:
                t.close()
        return sorted(collector.found.values(), key=lambda p: p["name"].lower())

    # ------------------------------------------------------------ Gemerkte Adressen
    def manual(self) -> list[str]:
        try:
            return [normalize_address(a) for a in json.loads(self.file.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError, ShowError):
            return []

    def _save(self, addresses: list[str]) -> None:
        self.file.write_text(json.dumps(addresses), encoding="utf-8")

    def add(self, address: str) -> str:
        address = normalize_address(address)
        if address not in self.manual():
            self._save(self.manual() + [address])
        return address

    def remove(self, address: str) -> None:
        self._save([a for a in self.manual() if a != address])

    # ------------------------------------------------------------ Austausch per HTTP
    @staticmethod
    def _session(total: float) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total, connect=4))

    async def shows(self, address: str) -> dict:
        address = normalize_address(address)
        try:
            async with self._session(8) as s, s.get(f"http://{address}/api/shows") as r:
                if r.status == 404:
                    raise ShowError(f"KellerLicht auf {address} kann noch keine Shows teilen, bitte dort aktualisieren")
                d = await r.json()
                return {"name": str(d["host"]), "shows": [
                    {k: x.get(k) for k in ("name", "saved_at", "fixtures", "sequences", "hash")} for x in d["shows"]]}
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ShowError(f"{address} ist nicht erreichbar. Läuft dort KellerLicht?") from None

    async def download(self, address: str, name: str, dest: Path) -> None:
        address = normalize_address(address)
        try:
            async with self._session(600) as s, s.get(f"http://{address}/api/shows/file", params={"name": name}) as r:
                if r.status != 200:
                    raise ShowError(f"{address} hat keine Show „{name}“")
                size = 0
                with dest.open("wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 18):
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise ShowError("Showdatei ist zu groß")
                        f.write(chunk)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise ShowError(f"Verbindung zu {address} abgebrochen") from None

    async def upload(self, address: str, name: str, path: Path) -> None:
        address = normalize_address(address)
        try:
            with path.open("rb") as f:
                form = aiohttp.FormData()
                form.add_field("file", f, filename=name + SUFFIX, content_type="application/zip")
                async with self._session(600) as s, s.post(f"http://{address}/api/shows/import", data=form) as r:
                    if r.status == 404:
                        raise ShowError(f"KellerLicht auf {address} kann noch keine Shows teilen, bitte dort aktualisieren")
                    d = await r.json()
                    if not d.get("ok"):
                        raise ShowError(f"{address}: {d.get('msg', 'Fehler')}")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError):
            raise ShowError(f"{address} ist nicht erreichbar. Läuft dort KellerLicht?") from None
