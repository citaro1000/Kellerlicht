"""QR-Code für die Adresse der Bedienseite: ohne Internet und ohne zusätzliches Paket.

Nur was dafür nötig ist: Byte-Modus, Fehlerkorrektur M, Version 1 bis 6, also Texte bis 106 Byte (ISO/IEC 18004).
"""
from __future__ import annotations

# Version -> Prüfbytes je Block, Datenbytes je Block, Zahl der Blöcke
BLOCKS = {1: (10, 16, 1), 2: (16, 28, 1), 3: (26, 44, 1), 4: (18, 32, 2), 5: (24, 43, 2), 6: (16, 27, 4)}
MAX_BYTES = BLOCKS[6][1] * BLOCKS[6][2] - 2
MASKS = (lambda x, y: (x + y) % 2, lambda x, y: y % 2, lambda x, y: x % 3, lambda x, y: (x + y) % 3,
         lambda x, y: (x // 3 + y // 2) % 2, lambda x, y: x * y % 2 + x * y % 3,
         lambda x, y: (x * y % 2 + x * y % 3) % 2, lambda x, y: ((x + y) % 2 + x * y % 3) % 2)


def _mul(a: int, b: int) -> int:
    res = 0
    while b:
        if b & 1:
            res ^= a
        a = a << 1 ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return res


def _check_bytes(data: list[int], count: int) -> list[int]:
    """Reed-Solomon-Prüfbytes"""
    gen, root = [1], 1
    for _ in range(count):
        gen = [a ^ _mul(b, root) for a, b in zip(gen + [0], [0] + gen)]
        root = _mul(root, 2)
    rest = data + [0] * count
    for i in range(len(data)):
        lead = rest[i]
        for j, g in enumerate(gen):
            rest[i + j] ^= _mul(g, lead)
    return rest[len(data):]


def _bits(text: str) -> tuple[int, str]:
    raw = text.encode()
    version = next((v for v, (_, size, n) in BLOCKS.items() if size * n - 2 >= len(raw)), None)
    if version is None:
        raise ValueError("Text zu lang für den QR-Code")
    count, size, n = BLOCKS[version]
    bits = "0100" + f"{len(raw):08b}" + "".join(f"{b:08b}" for b in raw) + "0000"
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * (size * n)
    blocks = [data[i * size:(i + 1) * size] for i in range(n)]
    checks = [_check_bytes(b, count) for b in blocks]
    mixed = [b for part in (blocks, checks) for column in zip(*part) for b in column]
    return version, "".join(f"{b:08b}" for b in mixed) + "0" * 7     # ab Version 2 bleiben 7 Felder übrig


def _penalty(m: list[list[int]]) -> int:
    n, res = len(m), 0
    for lines in (m, list(zip(*m))):
        for line in lines:
            text = "".join(map(str, line))
            run = 1
            for a, b in zip(text, text[1:] + "x"):
                if a == b:
                    run += 1
                    continue
                res += run - 2 if run >= 5 else 0
                run = 1
            res += 40 * sum(text[i:i + 11] in ("10111010000", "00001011101") for i in range(n - 10))
    res += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] for y in range(n - 1) for x in range(n - 1))
    return res + 10 * int(abs(sum(map(sum, m)) * 20 / (n * n) - 10))


def qr_rows(text: str) -> list[str]:
    """Der Code als Zeilen aus 0 (hell) und 1 (dunkel), ohne den hellen Rand."""
    version, bits = _bits(text)
    n = 17 + 4 * version
    base: list[list[int | None]] = [[None] * n for _ in range(n)]
    for i in range(n):                                   # Taktlinien
        base[6][i] = base[i][6] = 1 - i % 2
    if version > 1:                                      # kleines Ausrichtungsmuster unten rechts
        for y in range(-2, 3):
            for x in range(-2, 3):
                base[n - 7 + y][n - 7 + x] = int(max(abs(x), abs(y)) != 1)
    for cy, cx in ((3, 3), (3, n - 4), (n - 4, 3)):      # drei große Ecken mit hellem Rand
        for y in range(-4, 5):
            for x in range(-4, 5):
                if 0 <= cy + y < n and 0 <= cx + x < n:
                    base[cy + y][cx + x] = int(max(abs(x), abs(y)) not in (2, 4))
    # Felder der Formatangabe, zweimal vorhanden, vom niedrigsten Bit an
    first = [(y, 8) for y in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, x) for x in (7, 5, 4, 3, 2, 1, 0)]
    second = [(8, n - 1 - i) for i in range(8)] + [(n - 7 + i, 8) for i in range(7)]
    for y, x in first + second:
        base[y][x] = 0
    base[n - 8][8] = 1

    free, up = [], True                                  # im Zickzack von rechts unten
    for right in [*range(n - 1, 6, -2), 5, 3, 1]:
        for y in (range(n - 1, -1, -1) if up else range(n)):
            free += [(y, x) for x in (right, right - 1) if base[y][x] is None]
        up = not up

    best = None
    for number, mask in enumerate(MASKS):
        m = [row[:] for row in base]
        for (y, x), bit in zip(free, bits):
            m[y][x] = int(bit) ^ (mask(x, y) == 0)
        rest = number << 10                              # Stufe M hat die Kennung 00
        for i in range(4, -1, -1):
            if rest >> (i + 10) & 1:
                rest ^= 0x537 << i
        code = (number << 10 | rest) ^ 0x5412
        for places in (first, second):
            for i, (y, x) in enumerate(places):
                m[y][x] = code >> i & 1
        score = _penalty(m)
        if best is None or score < best[0]:
            best = score, m
    return ["".join(map(str, row)) for row in best[1]]
