"""Hardware-DMX über die UART des Raspberry Pi (GPIO14/TXD) + RS485-Treiber (z. B. MAX485).

Verdrahtung: GPIO14 (TXD, Pin 8) -> DI des MAX485, DE+RE auf 3,3 V (nur Senden),
A/B an XLR Pin 3/2, GND an Pin 1. Auf dem Pi 4 muss die PL011-UART auf GPIO14
liegen (in /boot/firmware/config.txt: enable_uart=1 und dtoverlay=disable-bt).

Benötigt `pyserial`. Experimentell: an echter Hardware noch nicht getestet.
"""
from __future__ import annotations

import time


class UartDmx:
    def __init__(self, device: str = "/dev/ttyAMA0"):
        import serial  # erst hier, damit der Rest ohne pyserial läuft

        self.ser = serial.Serial(device, baudrate=250000, bytesize=8,
                                 parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_TWO)

    def send(self, universe: int, data: bytes) -> None:
        # Break (>= 88 µs) und Mark-after-Break (>= 8 µs), dann Startcode + 512 Slots
        self.ser.break_condition = True
        time.sleep(0.00012)
        self.ser.break_condition = False
        time.sleep(0.000012)
        self.ser.write(b"\x00" + bytes(data[:512]).ljust(512, b"\x00"))
        self.ser.flush()

    def close(self) -> None:
        self.ser.close()
