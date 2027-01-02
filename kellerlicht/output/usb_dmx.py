"""DMX über USB-Interfaces mit FTDI-Chip (Raspberry Pi/Linux und Windows).

Zwei Bauarten:

* ``open``: Der Chip ist nur ein USB-Seriell-Wandler mit RS485-Treiber (Enttec Open DMX USB und
  Nachbauten, FTDI-RS485-Kabel). Break und Bildrate erzeugt der Rechner.
* ``pro``: Im Interface steckt zusätzlich ein Mikrocontroller, der das DMX-Timing übernimmt
  (Enttec DMX USB Pro und kompatible). Er bekommt die Werte in Nachrichten verpackt.

Die Ausgabe läuft in einem eigenen Thread, weil Break und Schreiben blockieren. Wird das Interface
abgezogen, sucht der Thread es weiter und sendet nach dem Einstecken von selbst wieder.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("kellerlicht")

FTDI_VID = 0x0403
TYPES = ("auto", "open", "pro")
TYPE_NAMES = {"open": "Open DMX", "pro": "DMX USB Pro"}
FPS = {"open": 30, "pro": 40}
RETRY_SECONDS = 2.0

DMX_BAUD = 250000
BREAK_BAUD = 57600
BREAK_SECONDS = 0.002      # 0,2 ms für das Byte, der Rest für die USB-Verzögerung

# 513 Slots zu 11 Bit bei 250 kBaud, plus Reserve für USB-Verzögerung
FRAME_SECONDS = 513 * 11 / DMX_BAUD + 0.003

SEND_DMX = 6
GET_SERIAL = 10


def pro_message(label: int, data: bytes = b"") -> bytes:
    return bytes([0x7E, label, len(data) & 0xFF, len(data) >> 8]) + data + b"\xE7"


def find_device() -> str:
    """Anschluss des ersten FTDI-Geräts. Eines, das sich mit „DMX“ meldet, hat Vorrang."""
    from serial.tools import list_ports

    ports = [p for p in list_ports.comports() if p.vid == FTDI_VID]
    if not ports:
        raise OSError("kein FTDI-Interface gefunden")
    ports.sort(key=lambda p: ("DMX" not in (p.product or "").upper(), p.device))
    if len(ports) > 1:
        log.info("Mehrere FTDI-Geräte: %s", ", ".join(p.device for p in ports))
    return ports[0].device


def open_port(device: str):
    import serial

    ser = serial.Serial(baudrate=DMX_BAUD, bytesize=8, parity=serial.PARITY_NONE,
                        stopbits=serial.STOPBITS_TWO, timeout=0.2, write_timeout=1)
    ser.port = device
    ser.rts = False    # schaltet bei Open-DMX-Interfaces den RS485-Treiber auf Senden
    ser.open()
    return ser


def detect_type(ser) -> str:
    """Nur ein Pro antwortet auf die Frage nach seiner Seriennummer."""
    for _ in range(2):
        ser.reset_input_buffer()
        ser.write(pro_message(GET_SERIAL))
        # davor können schon empfangene DMX-Pakete stehen, deshalb suchen statt genau vergleichen
        if bytes([0x7E, GET_SERIAL, 4, 0]) in ser.read(64):
            return "pro"
    return "open"


def send_open(ser, slots: bytes) -> None:
    # Der Break ist ein Nullbyte mit niedriger Baudrate: Startbit und 8 Datenbits halten die Leitung 156 µs auf 0,
    # die Stoppbits danach sind der Mark-after-Break. Der Break-Befehl des Chips (break_condition) genügt nicht:
    # Viele RS485-Interfaces schalten ihren Sender über TXDEN nur ein, während der Chip Bytes sendet. Dann kommen zwar
    # Daten auf die Leitung, aber kein Break, und die Geräte erkennen keinen Anfang.
    ser.baudrate = BREAK_BAUD
    ser.write(b"\x00")
    time.sleep(BREAK_SECONDS)
    ser.baudrate = DMX_BAUD
    end = time.monotonic() + FRAME_SECONDS
    ser.write(slots)
    # write() kehrt zurück, bevor der Chip fertig gesendet hat. Ein zu früher Wechsel der Baudrate würde die letzten
    # Kanäle verfälschen. flush() hilft nicht: pyserial wartet darin unter Windows in 50-ms-Schritten.
    time.sleep(max(0.0, end - time.monotonic()))


def send_pro(ser, slots: bytes) -> None:
    ser.write(pro_message(SEND_DMX, slots))


SENDERS = {"open": send_open, "pro": send_pro}


class UsbWorker:
    """Thread, der ein USB-Interface sucht, bedient und nach einem Fehler neu sucht. `_session` ist je Gerät anders."""
    label = ""

    def __init__(self):
        self.ok = False
        self.status = "wird gesucht"
        self._slots = bytes(513)    # Startcode 0 + 512 Kanäle
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=self.label, daemon=True)
        self._thread.start()

    def send(self, universe: int, data: bytes) -> None:
        """Übernimmt den neuesten Stand. Gesendet wird im Thread."""
        self._slots = b"\x00" + bytes(data[:512]).ljust(512, b"\x00")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(3)

    def _set_status(self, ok: bool, text: str) -> None:
        if (ok, text) != (self.ok, self.status):
            log.log(logging.INFO if ok else logging.WARNING, "%s: %s", self.label, text)
        self.ok, self.status = ok, text

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as e:   # abgezogen, belegt, keine Rechte …: später neu versuchen
                self._set_status(False, str(e) or type(e).__name__)
                self._stop.wait(RETRY_SECONDS)

    def _session(self) -> None:
        """Öffnet das Gerät und sendet, bis `_stop` gesetzt ist. Fehler als Ausnahme."""
        raise NotImplementedError


class UsbDmx(UsbWorker):
    label = "USB-DMX"

    def __init__(self, device: str = "auto", kind: str = "auto"):
        self.device = device
        self.kind = kind
        super().__init__()

    def _session(self) -> None:
        if self.kind not in TYPES:
            raise ValueError(f"type {self.kind!r} unbekannt, möglich: {', '.join(TYPES)}")
        device = find_device() if self.device == "auto" else self.device
        with open_port(device) as ser:
            kind = detect_type(ser) if self.kind == "auto" else self.kind
            send = SENDERS[kind]
            period = 1.0 / FPS[kind]
            nxt = time.monotonic()
            while not self._stop.is_set():
                send(ser, self._slots)
                self._set_status(True, f"{TYPE_NAMES[kind]} an {device}")
                nxt = max(nxt + period, time.monotonic())
                self._stop.wait(nxt - time.monotonic())
