"""Streaming-ACN (ANSI E1.31) Sender, ohne externe Abhängigkeiten."""
from __future__ import annotations

import socket
import struct
import uuid

ACN_ID = b"ASC-E1.17\x00\x00\x00"
PORT = 5568


def multicast_ip(universe: int) -> str:
    return f"239.255.{(universe >> 8) & 0xFF}.{universe & 0xFF}"


def build_packet(cid: bytes, source_name: str, universe: int, seq: int,
                 data: bytes, priority: int = 100) -> bytes:
    """Baut ein E1.31-Datenpaket (Root-, Framing- und DMP-Layer) mit Startcode 0."""
    slots = bytes([0]) + bytes(data[:512]).ljust(512, b"\x00")
    dmp_len = 10 + len(slots)
    framing_len = 77 + dmp_len
    root_len = 22 + framing_len

    root = struct.pack("!HH12sHI16s", 0x0010, 0x0000, ACN_ID,
                       0x7000 | root_len, 0x00000004, cid)
    name = source_name.encode("utf-8")[:63].ljust(64, b"\x00")
    framing = struct.pack("!HI64sBHBBH", 0x7000 | framing_len, 0x00000002, name,
                          priority, 0, seq & 0xFF, 0, universe)
    dmp = struct.pack("!HBBHHH", 0x7000 | dmp_len, 0x02, 0xA1, 0x0000, 0x0001,
                      len(slots)) + slots
    return root + framing + dmp


class SacnSender:
    def __init__(self, source_name: str = "KellerLicht", cid: str | None = None,
                 unicast: dict[int, str] | None = None, bind_ip: str = "",
                 priority: int = 100):
        self.cid = uuid.UUID(cid).bytes if cid else uuid.uuid4().bytes
        self.source_name = source_name
        self.unicast = unicast or {}
        self.priority = priority
        self.seq: dict[int, int] = {}
        self.failed: dict[int, str] = {}     # Universum -> letzter Sendefehler
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 8)
        if bind_ip:
            try:
                self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(bind_ip))
            except OSError as e:
                self.sock.close()
                raise OSError(f"Netzwerk {bind_ip} nicht gefunden ({e.strerror or e})") from None

    def send(self, universe: int, data: bytes) -> None:
        s = self.seq.get(universe, 0)
        self.seq[universe] = (s + 1) & 0xFF
        pkt = build_packet(self.cid, self.source_name, universe, s, data, self.priority)
        dest = self.unicast.get(universe, multicast_ip(universe))
        try:
            self.sock.sendto(pkt, (dest, PORT))
            self.failed.pop(universe, None)
        except OSError as e:   # z. B. kein Netzwerk: weiterlaufen
            self.failed[universe] = e.strerror or str(e)

    def close(self) -> None:
        self.sock.close()
