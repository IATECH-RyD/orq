"""A QR code for the pairing link, drawn in the terminal. Bytes in, modules out; nothing else.

Only what one link needs: byte mode, error correction level L, versions 1 to 9 (up to 230 bytes).
Written after ISO/IEC 18004 so that pairing a phone does not cost a dependency.
"""

from __future__ import annotations

#: per version: (error correction codewords per block, blocks, data codewords per block), level L
_BLOCKS = {1: (7, 1, 19), 2: (10, 1, 34), 3: (15, 1, 55), 4: (20, 1, 80), 5: (26, 1, 108),
           6: (18, 2, 68), 7: (20, 2, 78), 8: (24, 2, 97), 9: (30, 2, 116)}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46]}

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _generator(degree: int) -> list[int]:
    """Coefficients of the Reed-Solomon generator polynomial, highest power first, without the leading 1."""
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _mul(root, 2)
    return result


def _remainder(data: list[int], degree: int) -> list[int]:
    """Reed-Solomon error correction codewords for one block."""
    generator = _generator(degree)
    result = [0] * degree
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for j in range(degree):
            result[j] ^= _mul(generator[j], factor)
    return result


def _codewords(data: bytes, version: int) -> list[int]:
    ec, blocks, per_block = _BLOCKS[version]
    capacity = blocks * per_block
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(7, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    words += [pad[i % 2] for i in range(capacity - len(words))]
    parts = [words[i * per_block:(i + 1) * per_block] for i in range(blocks)]
    checks = [_remainder(part, ec) for part in parts]
    out = [part[i] for i in range(per_block) for part in parts]
    out += [check[i] for i in range(ec) for check in checks]
    return out


def matrix(data: bytes) -> list[list[bool]]:
    """The code as rows of modules, ``True`` for dark. Raises ``ValueError`` if it does not fit."""
    version = next((v for v, (_, blocks, per) in _BLOCKS.items() if len(data) <= blocks * per - 2), None)
    if version is None:
        raise ValueError("el texto no cabe en un código QR de este tamaño")
    size = 17 + 4 * version
    dark = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x: int, y: int, value: bool) -> None:
        dark[y][x] = value
        fixed[y][x] = True

    for i in range(size):                                     # timing
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):     # finders, with their light border
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    spots = _ALIGN[version]
    for i, cx in enumerate(spots):                            # alignment
        for j, cy in enumerate(spots):
            if (i, j) in ((0, 0), (0, len(spots) - 1), (len(spots) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def put_format(mask: int) -> None:
        value = (1 << 3) | mask                               # level L
        rem = value
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((value << 10) | rem) ^ 0x5412
        bit = lambda i: bool((bits >> i) & 1)  # noqa: E731
        for i in range(6):
            put(8, i, bit(i))
        put(8, 7, bit(6))
        put(8, 8, bit(7))
        put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)

    put_format(0)                                             # reserves the cells; the real one comes later
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (version << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, bool((bits >> i) & 1))
            put(b, a, bool((bits >> i) & 1))

    words = _codewords(data, version)
    total = len(words) * 8
    index = 0
    right = size - 1
    while right >= 1:                                         # two columns at a time, snaking up and down
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not fixed[y][x] and index < total:
                    dark[y][x] = bool((words[index >> 3] >> (7 - (index & 7))) & 1)
                    index += 1
        right -= 2

    masks = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)

    def masked(mask: int) -> list[list[bool]]:
        put_format(mask)
        rule = masks[mask]
        return [[dark[y][x] ^ (not fixed[y][x] and rule(x, y)) for x in range(size)] for y in range(size)]

    return min((masked(m) for m in range(8)), key=_penalty)


def _penalty(grid: list[list[bool]]) -> int:
    """How hard the pattern is to read, as the standard scores it. Lower is better."""
    size = len(grid)
    score = 0
    lines = grid + [list(col) for col in zip(*grid)]
    finder = [True, False, True, True, True, False, True]
    for line in lines:
        run = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run += 1
            else:
                score += run - 2 if run >= 5 else 0
                run = 1
        score += run - 2 if run >= 5 else 0
        for i in range(size - 6):
            if line[i:i + 7] == finder:
                before = line[max(0, i - 4):i]
                after = line[i + 7:i + 11]
                if (len(before) == 4 and not any(before)) or (len(after) == 4 and not any(after)):
                    score += 40
    for y in range(size - 1):
        for x in range(size - 1):
            if grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                score += 3
    filled = sum(map(sum, grid))
    score += 10 * (abs(filled * 20 - size * size * 10) // (size * size))
    return score


def terminal(data: bytes, quiet: int = 3) -> str:
    """The code as text for a terminal: two rows of modules per line, black on white whatever its theme."""
    grid = matrix(data)
    size = len(grid) + 2 * quiet
    full = [[False] * size for _ in range(quiet)] + [[False] * quiet + row + [False] * quiet for row in grid] \
        + [[False] * size for _ in range(quiet)]
    if len(full) % 2:
        full.append([False] * size)
    ink = {True: "16", False: "231"}
    out = []
    for y in range(0, len(full), 2):
        line = "".join(f"\x1b[38;5;{ink[top]};48;5;{ink[bottom]}m▀" for top, bottom in zip(full[y], full[y + 1]))
        out.append(line + "\x1b[0m")
    return "\n".join(out)
