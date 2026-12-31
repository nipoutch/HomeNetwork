"""QR code, pour montrer un secret à un téléphone. Écrit ici pour ne dépendre d'aucun paquet ni d'aucun site : le secret ne sort pas du serveur.

Norme ISO 18004, réduite au nécessaire : octets, correction d'erreur M, versions 1 à 10 (213 octets au plus).
"""
from __future__ import annotations

from .lang import T

# Version -> (octets de correction par bloc, [(nombre de blocs, octets de données par bloc)…])
BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]),
          8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)])}
MARKS = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
MASKS = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
         lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0]

EXP, LOG = [0] * 512, [0] * 256                    # corps de Galois à 256 éléments
_x = 1
for _i in range(255):
    EXP[_i] = EXP[_i + 255] = _x
    LOG[_x] = _i
    _x = _x << 1 ^ (0x11D if _x & 0x80 else 0)


def _correction(data: list[int], count: int) -> list[int]:
    """Octets de Reed-Solomon : le reste de la division par le polynôme générateur."""
    gen = [1]
    for i in range(count):
        gen = [a ^ (EXP[LOG[b] + i] if b else 0) for a, b in zip([*gen, 0], [0, *gen])]
    rest = [*data, *[0] * count]
    for i in range(len(data)):
        if lead := rest[i]:
            for j, g in enumerate(gen):
                rest[i + j] ^= EXP[LOG[g] + LOG[lead]] if g else 0
    return rest[len(data):]


def _bch(value: int, poly: int, bits: int) -> int:
    rest = value << bits
    while rest.bit_length() > bits:
        rest ^= poly << rest.bit_length() - poly.bit_length()
    return value << bits | rest


def _codewords(data: bytes) -> tuple[int, list[int]]:
    for version, (count, groups) in BLOCKS.items():
        room, wide = sum(n * size for n, size in groups), 8 if version < 10 else 16
        if 4 + wide + 8 * len(data) <= 8 * room:
            break
    else:
        raise ValueError(T("texte trop long pour ce QR code"))
    bits = f"{4:04b}{len(data):0{wide}b}" + "".join(f"{b:08b}" for b in data)
    bits += "0" * min(4, 8 * room - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(room - len(words))]
    blocks, at = [], 0
    for n, size in groups:
        for _ in range(n):
            blocks.append(words[at:at + size])
            at += size
    fixes = [_correction(b, count) for b in blocks]
    mixed = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    return version, mixed + [f[i] for i in range(count) for f in fixes]


def _penalty(grid: list[list[int]]) -> int:
    """Note d'un masque : plus elle est basse, plus le code se lit facilement."""
    size, total = len(grid), 0
    for rows in (grid, list(map(list, zip(*grid)))):
        for row in rows:
            text = "".join(map(str, row))
            run = 1
            for a, b in zip(text, text[1:] + "x"):
                if a == b:
                    run += 1
                else:
                    total += run - 2 if run >= 5 else 0
                    run = 1
            total += 40 * sum(text.startswith(p, i) for p in ("10111010000", "00001011101") for i in range(size - 10))
    total += 3 * sum(grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1] for r in range(size - 1) for c in range(size - 1))
    dark = 100 * sum(map(sum, grid)) / size ** 2
    return total + 10 * int(abs(dark - 50) / 5)


def matrix(text: str) -> list[str]:
    """Lignes de « 0 » et de « 1 » (1 : carré noir), sans la marge blanche."""
    version, words = _codewords(text.encode())
    size = 17 + 4 * version
    grid = [[0] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(r: int, c: int, dark) -> None:
        grid[r][c], fixed[r][c] = int(dark), True

    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):       # trois repères de coin, et leur bord blanc
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= top + r < size and 0 <= left + c < size:
                    put(top + r, left + c, 0 <= r <= 6 and 0 <= c <= 6 and (r in (0, 6) or c in (0, 6) or 2 <= r <= 4 and 2 <= c <= 4))
    for r in MARKS[version]:
        for c in MARKS[version]:
            if not (fixed[r][c]):
                for i in range(-2, 3):
                    for j in range(-2, 3):
                        put(r + i, c + j, max(abs(i), abs(j)) != 1)
    for i in range(8, size - 8):                   # pointillés
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    if version >= 7:
        info = _bch(version, 0x1F25, 12)
        for i in range(18):
            put(size - 11 + i % 3, i // 3, info >> i & 1)
            put(i // 3, size - 11 + i % 3, info >> i & 1)

    def seal(target, mask: int) -> None:
        """Niveau de correction et masque, écrits deux fois."""
        info = _bch(mask, 0x537, 10) ^ 0x5412      # M s'écrit 00
        for i in range(15):
            bit = info >> i & 1
            r, c = (i, 8) if i < 6 else (i + 1, 8) if i < 8 else (8, 7) if i == 8 else (8, 14 - i)
            target(r, c, bit)
            target(*((8, size - 1 - i) if i < 8 else (size - 15 + i, 8)), bit)
        target(size - 8, 8, 1)
    seal(put, 0)

    bits = iter("".join(f"{w:08b}" for w in words))
    for right in range(size - 1, 0, -2):           # deux colonnes à la fois, en serpentant depuis le coin en bas à droite
        right -= right <= 6
        for step in range(size):
            r = step if right + 1 & 2 else size - 1 - step
            for c in (right, right - 1):
                if not fixed[r][c]:
                    grid[r][c] = int(next(bits, "0"))
    best = None
    for n, mask in enumerate(MASKS):
        out = [[v ^ (not fixed[r][c] and mask(r, c)) for c, v in enumerate(row)] for r, row in enumerate(grid)]
        seal(lambda r, c, bit: out[r].__setitem__(c, bit), n)
        if best is None or _penalty(out) < best[0]:
            best = _penalty(out), out
    return ["".join(map(str, row)) for row in best[1]]
