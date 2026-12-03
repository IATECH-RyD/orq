"""The Nova IA star, drawn for a terminal.

The organisation's mark is a four-pointed star with curved sides in a very pale cyan, a white
core, and four short teal points behind it on the diagonals. Here it is built from that geometry
rather than from a reduced copy of the image: a shrunken picture loses the body of the star and
leaves thin lines, while the curve can be sampled at any size and stay solid.

Everything is drawn with half-block characters, two pixel rows per line of text.
"""

from __future__ import annotations

from functools import lru_cache

from rich.text import Text

PALE = "#daf9fe"       # the body of the star
TEAL = "#1b98ac"       # the short points behind it
CORE = "#ffffff"
NIGHT = "#0b1118"      # the dark the mark sits on

#: what each cell of a grid is: core, body, soft edge, faint tip, teal point
SHADES = {"W": CORE, "#": PALE, "+": "#9fd3dc", ":": "#4d8591", "t": TEAL}
#: the same star a moment later, when it catches the light
GLINT = {"W": CORE, "#": "#f2feff", "+": "#d3f6fb", ":": "#8ed0db", "t": "#35c4da"}

#: the header's star: nine pixels across, tuned by hand. A small body and points one pixel wide,
#: so that it reads as a star and not as a diamond; the four teal accents sit on the diagonals.
#: The last row is empty only because pixels are drawn two rows to a line of text.
MARK = (
    "....+....",
    "....#....",
    "..t.#.t..",
    "..+###+..",
    "+###W###+",
    "..+###+..",
    "..t.#.t..",
    "....#....",
    "....+....",
    ".........",
)
MARK_ROWS = len(MARK) // 2
MARK_WIDTH = len(MARK[0])


def _inside(x: float, y: float, power: float, radius: float) -> bool:
    return abs(x) ** power + abs(y) ** power <= radius ** power


@lru_cache(maxsize=8)
def star_grid(size: int, power: float = 0.54) -> tuple[str, ...]:
    """The star sampled on a ``size`` by ``size`` grid of pixels.

    The outline is the curve ``|x|^p + |y|^p = 1``. The lower ``p`` is, the slimmer the body and the
    longer the points look; 0.54 is what the mark itself measures. The teal points are a smaller copy
    of the same curve turned 45 degrees, behind it.
    """
    sub = 5
    rows = []
    for py in range(size):
        row = ""
        for px in range(size):
            main = back = 0
            for sy in range(sub):
                for sx in range(sub):
                    x = ((px + (sx + 0.5) / sub) / size) * 2 - 1
                    y = ((py + (sy + 0.5) / sub) / size) * 2 - 1
                    if _inside(x, y, power, 1.0):
                        main += 1
                    elif _inside((x + y) / 2 ** 0.5, (x - y) / 2 ** 0.5, power, 0.62):
                        back += 1
            main_cover, back_cover = main / (sub * sub), back / (sub * sub)
            cx, cy = (px + 0.5) / size * 2 - 1, (py + 0.5) / size * 2 - 1
            if main_cover >= 0.55:
                row += "W" if (cx * cx + cy * cy) ** 0.5 < 0.17 else "#"
            elif back_cover >= 0.30:
                row += "t"
            elif main_cover >= 0.25:
                row += "+"
            elif main_cover >= 0.08:
                row += ":"
            else:
                row += "."
        rows.append(row)
    return tuple(rows)


def draw(grid: tuple[str, ...], shades: dict[str, str] = SHADES) -> list[Text]:
    """A pixel grid as lines of text, two pixel rows per line."""
    lines = []
    for y in range(0, len(grid) - 1, 2):
        upper, lower = grid[y], grid[y + 1]
        line = Text()
        for x in range(len(upper)):
            top, bottom = shades.get(upper[x]), shades.get(lower[x])
            if top and bottom:
                line.append("▀", style=f"{top} on {bottom}")
            elif top:
                line.append("▀", style=top)
            elif bottom:
                line.append("▄", style=bottom)
            else:
                line.append(" ")
        lines.append(line)
    return lines


def star_art(size: int = 34) -> list[Text]:
    """The star for the screen with nothing open."""
    return draw(star_grid(size))


def mark_lines(phase: int | None = None) -> list[Text]:
    """The five lines of the star in the header.

    With a ``phase`` (a number that changes every second) the star twinkles between its resting
    colours and a brighter glint: it is how the header shows, without a word, that agents are
    working. Without one it rests.
    """
    return draw(MARK, GLINT if phase is not None and phase % 2 else SHADES)


def wordmark() -> Text:
    text = Text()
    text.append("NOVA ", style=f"bold {CORE}")
    text.append("IA", style=f"bold {TEAL}")
    return text
