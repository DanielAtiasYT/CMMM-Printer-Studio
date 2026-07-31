"""Deterministic bitmap-font rendering for text placement.

The renderer is deliberately independent from Tk so it can be tested without a
display and reused by dialogs, previews, or import tools.  Coordinates returned
by :func:`render_text` are sparse, stable, and normalized to the top-left ink
pixel at ``(0, 0)``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping


DEFAULT_FONT_ID = "original_6row"
DEFAULT_LETTER_SPACING = 1
DEFAULT_WORD_SPACING = 5
DEFAULT_LINE_SPACING = 1
DEFAULT_TAB_SIZE = 4
MAX_SPACING = 1_000
MAX_TAB_SIZE = 32

UNSUPPORTED_ERROR = "error"
UNSUPPORTED_REPLACE = "replace"
UNSUPPORTED_POLICIES = (UNSUPPORTED_ERROR, UNSUPPORTED_REPLACE)

Glyph = tuple[str, ...]
Pixel = tuple[int, int]


class TextRenderError(ValueError):
    """Base class for user-correctable text rendering errors."""


class UnknownFontError(TextRenderError):
    """Raised when a requested bitmap-font id is not registered."""


class UnsupportedCharacterError(TextRenderError):
    """Raised when strict rendering encounters unsupported characters."""

    def __init__(self, issues: Iterable["TextIssue"]) -> None:
        self.issues = tuple(issues)
        if not self.issues:
            message = "The text contains an unsupported character."
        elif len(self.issues) == 1:
            issue = self.issues[0]
            message = (
                f"Unsupported character {issue.display_character} at "
                f"line {issue.line}, column {issue.column}."
            )
        else:
            preview = ", ".join(
                f"{issue.display_character} at {issue.line}:{issue.column}"
                for issue in self.issues[:3]
            )
            remaining = len(self.issues) - 3
            suffix = f" (+{remaining} more)" if remaining > 0 else ""
            message = f"Unsupported characters: {preview}{suffix}."
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class TextIssue:
    """Location and value of one unsupported source character."""

    index: int
    line: int
    column: int
    character: str

    @property
    def display_character(self) -> str:
        if self.character == "\t":
            return "TAB"
        if self.character == "\n":
            return "NEWLINE"
        if self.character.isprintable():
            return repr(self.character)
        return f"U+{ord(self.character):04X}"


@dataclass(frozen=True, slots=True)
class BitmapFont:
    """One immutable fixed-height bitmap font."""

    id: str
    name: str
    height: int
    glyphs: Mapping[str, Glyph]
    fallback_character: str | None = "?"
    fold_case: bool = True

    def glyph(self, character: str) -> Glyph | None:
        """Resolve a character, including sensible lowercase/Unicode aliases."""
        resolved = _resolve_character(
            character,
            self.glyphs,
            fold_case=self.fold_case,
        )
        return self.glyphs.get(resolved) if resolved is not None else None

    def resolved_character(self, character: str) -> str | None:
        return _resolve_character(
            character,
            self.glyphs,
            fold_case=self.fold_case,
        )


@dataclass(frozen=True, slots=True)
class TextMetrics:
    """Dimensions and counts for one render.

    ``width`` and ``height`` are the tight normalized ink dimensions used for
    selection placement. ``layout_width`` and ``layout_height`` additionally
    describe the font cells, whitespace, and blank lines entered by the user.
    """

    font_id: str
    font_name: str
    width: int
    height: int
    layout_width: int
    layout_height: int
    pixel_count: int
    line_count: int
    character_count: int
    glyph_count: int
    replacement_count: int
    line_widths: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RenderedText:
    """Sparse normalized bitmap plus rendering metrics."""

    pixels: tuple[Pixel, ...]
    metrics: TextMetrics

    @property
    def width(self) -> int:
        return self.metrics.width

    @property
    def height(self) -> int:
        return self.metrics.height

    @property
    def pixel_count(self) -> int:
        return self.metrics.pixel_count

    @property
    def empty(self) -> bool:
        return not self.pixels


def _glyph(*rows: str) -> Glyph:
    return tuple(rows)


# Exact glyphs recovered without conflicts from three verified historical
# printer rasters:
#
# - `Creature!  ` (66-column cyclic period)
# - `"I wear no mask," the King whispered, revealing Carcosa.` (335 columns)
# - `C.M.M.M Is The Game, The Original Machine Was Made By DanielAtias.`
#   (395 columns)
#
# Each historical character owns a fixed 5-column cell and each adjacent pair
# is separated by one blank column. The recovered dictionary stays separate
# from explicitly requested, style-compatible additions so its provenance
# remains clear.
_ORIGINAL_6ROW_RAW: dict[str, Glyph] = {
    " ": _glyph(".....", ".....", ".....", ".....", ".....", "....."),
    "!": _glyph("..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    '"': _glyph(".#.#.", ".#.#.", ".....", ".....", ".....", "....."),
    ",": _glyph(".....", ".....", ".....", ".....", "..#..", ".#..."),
    ".": _glyph(".....", ".....", ".....", ".....", ".....", "..#.."),
    "A": _glyph(".###.", "#...#", "#...#", "#####", "#...#", "#...#"),
    "B": _glyph("####.", "#...#", "####.", "#...#", "#...#", "####."),
    "C": _glyph(".###.", "#...#", "#....", "#....", "#...#", ".###."),
    "D": _glyph("####.", "#...#", "#...#", "#...#", "#...#", "####."),
    "G": _glyph(".###.", "#...#", "#....", "#.###", "#...#", ".###."),
    "I": _glyph("#####", "..#..", "..#..", "..#..", "..#..", "#####"),
    "K": _glyph("#...#", "#..#.", "#.#..", "##...", "#.#..", "#...#"),
    "M": _glyph("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#"),
    "O": _glyph(".###.", "#...#", "#...#", "#...#", "#...#", ".###."),
    "T": _glyph("#####", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "W": _glyph("#...#", "#...#", "#...#", "#.#.#", "#.#.#", ".#.#."),
    "a": _glyph(".....", ".###.", "....#", ".####", "#...#", ".####"),
    "c": _glyph(".....", ".###.", "#....", "#....", "#...#", ".###."),
    "d": _glyph("....#", "....#", ".##.#", "#..##", "#...#", ".####"),
    "e": _glyph(".....", ".###.", "#...#", "#####", "#....", ".####"),
    "g": _glyph(".....", ".####", "#...#", ".####", "....#", ".###."),
    "h": _glyph("#....", "#....", "#.##.", "##..#", "#...#", "#...#"),
    "i": _glyph("..#..", ".....", ".##..", "..#..", "..#..", ".###."),
    "k": _glyph("#....", "#...#", "#..#.", "###..", "#..#.", "#...#"),
    "l": _glyph(".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "m": _glyph(".....", "##.##", "#.#.#", "#.#.#", "#...#", "#...#"),
    "n": _glyph(".....", "#.##.", "##..#", "#...#", "#...#", "#...#"),
    "o": _glyph(".....", ".###.", "#...#", "#...#", "#...#", ".###."),
    "p": _glyph(".....", "####.", "#...#", "####.", "#....", "#...."),
    "r": _glyph(".....", "#.##.", "##..#", "#....", "#....", "#...."),
    "s": _glyph(".....", ".####", "#....", ".###.", "....#", "####."),
    "t": _glyph("..#..", "..#..", "#####", "..#..", "..#..", "...##"),
    "u": _glyph(".....", "#...#", "#...#", "#...#", "#..##", ".##.#"),
    "v": _glyph(".....", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "w": _glyph(".....", "#...#", "#...#", "#.#.#", "#.#.#", ".#.#."),
    "y": _glyph(".....", "#...#", "#...#", ".####", "....#", ".###."),
}

# User-requested extensions in the same fixed-cell, six-row style. They do not
# alter any of the byte-verified historical glyphs above.
_ORIGINAL_6ROW_ADDITIONS: dict[str, Glyph] = {
    "0": _glyph(".###.", "#...#", "#..##", "#.#.#", "##..#", ".###."),
    "1": _glyph("..#..", ".##..", "..#..", "..#..", "..#..", ".###."),
    "2": _glyph(".###.", "#...#", "....#", "...#.", "..#..", "#####"),
    "3": _glyph("####.", "....#", ".###.", "....#", "....#", "####."),
    "4": _glyph("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#."),
    "5": _glyph("#####", "#....", "####.", "....#", "....#", "####."),
    "6": _glyph(".###.", "#....", "####.", "#...#", "#...#", ".###."),
    "7": _glyph("#####", "....#", "...#.", "..#..", ".#...", ".#..."),
    "8": _glyph(".###.", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": _glyph(".###.", "#...#", "#...#", ".####", "....#", ".###."),
    "E": _glyph("#####", "#....", "####.", "#....", "#....", "#####"),
    "F": _glyph("#####", "#....", "####.", "#....", "#....", "#...."),
    "H": _glyph("#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "J": _glyph("..###", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "L": _glyph("#....", "#....", "#....", "#....", "#....", "#####"),
    "N": _glyph("#...#", "##..#", "#.#.#", "#.#.#", "#..##", "#...#"),
    "P": _glyph("####.", "#...#", "#...#", "####.", "#....", "#...."),
    "Q": _glyph(".###.", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": _glyph("####.", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": _glyph(".####", "#....", ".###.", "....#", "....#", "####."),
    "U": _glyph("#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": _glyph("#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "X": _glyph("#...#", ".#.#.", "..#..", "..#..", ".#.#.", "#...#"),
    "Y": _glyph("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#.."),
    "Z": _glyph("#####", "....#", "...#.", "..#..", ".#...", "#####"),
    # This is the exact horizontal mirror of the recovered lowercase d.
    "b": _glyph("#....", "#....", "#.##.", "##..#", "#...#", "####."),
    "f": _glyph(".###.", ".#...", "####.", ".#...", ".#...", ".#..."),
    "j": _glyph("...#.", ".....", "..##.", "...#.", "#..#.", ".##.."),
    "q": _glyph(".....", ".####", "#...#", ".####", "....#", "....#"),
    "x": _glyph(".....", "#...#", ".#.#.", "..#..", ".#.#.", "#...#"),
    "z": _glyph(".....", "#####", "...#.", "..#..", ".#...", "#####"),
}


# A complete modern block alphabet retained as an alternative for text that
# uses characters not recoverable from the historical six-row printers.
_CLASSIC_5X7_RAW: dict[str, Glyph] = {
    "A": _glyph(".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": _glyph("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": _glyph(".####", "#....", "#....", "#....", "#....", "#....", ".####"),
    "D": _glyph("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": _glyph("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": _glyph("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": _glyph(".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."),
    "H": _glyph("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": _glyph("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "#####"),
    "J": _glyph("..###", "...#.", "...#.", "...#.", "...#.", "#..#.", ".##.."),
    "K": _glyph("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": _glyph("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": _glyph("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": _glyph("#...#", "##..#", "##..#", "#.#.#", "#..##", "#..##", "#...#"),
    "O": _glyph(".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": _glyph("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": _glyph(".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": _glyph("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": _glyph(".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": _glyph("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": _glyph("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": _glyph("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": _glyph("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": _glyph("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": _glyph("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": _glyph("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "0": _glyph(".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": _glyph("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": _glyph(".###.", "#...#", "....#", "...#.", "..#..", ".#...", "#####"),
    "3": _glyph("####.", "....#", "....#", ".###.", "....#", "....#", "####."),
    "4": _glyph("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": _glyph("#####", "#....", "#....", "####.", "....#", "....#", "####."),
    "6": _glyph(".###.", "#....", "#....", "####.", "#...#", "#...#", ".###."),
    "7": _glyph("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": _glyph(".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": _glyph(".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."),
    "!": _glyph("..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    '"': _glyph(".#.#.", ".#.#.", ".#.#.", ".....", ".....", ".....", "....."),
    "#": _glyph(".#.#.", ".#.#.", "#####", ".#.#.", "#####", ".#.#.", ".#.#."),
    "$": _glyph("..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."),
    "%": _glyph("##..#", "##.#.", "...#.", "..#..", ".#...", "#.##.", "#..##"),
    "&": _glyph(".##..", "#..#.", "#.#..", ".##..", "#.#.#", "#..#.", ".##.#"),
    "'": _glyph("..#..", "..#..", ".#...", ".....", ".....", ".....", "....."),
    "(": _glyph("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": _glyph(".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    "*": _glyph(".....", "#.#.#", ".###.", "#####", ".###.", "#.#.#", "....."),
    "+": _glyph(".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    ",": _glyph(".....", ".....", ".....", ".....", "..#..", "..#..", ".#..."),
    "-": _glyph(".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ".": _glyph(".....", ".....", ".....", ".....", ".....", ".....", "..#.."),
    "/": _glyph("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    ":": _glyph(".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
    ";": _glyph(".....", "..#..", "..#..", ".....", "..#..", "..#..", ".#..."),
    "<": _glyph("...#.", "..#..", ".#...", "#....", ".#...", "..#..", "...#."),
    "=": _glyph(".....", "#####", ".....", "#####", ".....", ".....", "....."),
    ">": _glyph(".#...", "..#..", "...#.", "....#", "...#.", "..#..", ".#..."),
    "?": _glyph(".###.", "#...#", "....#", "...#.", "..#..", ".....", "..#.."),
    "@": _glyph(".###.", "#...#", "#.###", "#.#.#", "#.###", "#....", ".####"),
    "[": _glyph(".###.", ".#...", ".#...", ".#...", ".#...", ".#...", ".###."),
    "\\": _glyph("#....", ".#...", ".#...", "..#..", "...#.", "...#.", "....#"),
    "]": _glyph(".###.", "...#.", "...#.", "...#.", "...#.", "...#.", ".###."),
    "^": _glyph("..#..", ".#.#.", "#...#", ".....", ".....", ".....", "....."),
    "_": _glyph(".....", ".....", ".....", ".....", ".....", ".....", "#####"),
    "`": _glyph(".#...", "..#..", ".....", ".....", ".....", ".....", "....."),
    "{": _glyph("...##", "..#..", "..#..", ".#...", "..#..", "..#..", "...##"),
    "|": _glyph("..#..", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "}": _glyph("##...", "..#..", "..#..", "...#.", "..#..", "..#..", "##..."),
    "~": _glyph(".....", ".....", ".##.#", "#.##.", ".....", ".....", "....."),
}


_COMPACT_3X5_RAW: dict[str, Glyph] = {
    "A": _glyph(".#.", "#.#", "###", "#.#", "#.#"),
    "B": _glyph("##.", "#.#", "##.", "#.#", "##."),
    "C": _glyph(".##", "#..", "#..", "#..", ".##"),
    "D": _glyph("##.", "#.#", "#.#", "#.#", "##."),
    "E": _glyph("###", "#..", "##.", "#..", "###"),
    "F": _glyph("###", "#..", "##.", "#..", "#.."),
    "G": _glyph(".##", "#..", "#.#", "#.#", ".##"),
    "H": _glyph("#.#", "#.#", "###", "#.#", "#.#"),
    "I": _glyph("###", ".#.", ".#.", ".#.", "###"),
    "J": _glyph("..#", "..#", "..#", "#.#", ".#."),
    "K": _glyph("#.#", "#.#", "##.", "#.#", "#.#"),
    "L": _glyph("#..", "#..", "#..", "#..", "###"),
    "M": _glyph("#.#", "###", "###", "#.#", "#.#"),
    "N": _glyph("#.#", "###", "###", "###", "#.#"),
    "O": _glyph(".#.", "#.#", "#.#", "#.#", ".#."),
    "P": _glyph("##.", "#.#", "##.", "#..", "#.."),
    "Q": _glyph(".#.", "#.#", "#.#", ".#.", "..#"),
    "R": _glyph("##.", "#.#", "##.", "#.#", "#.#"),
    "S": _glyph(".##", "#..", ".#.", "..#", "##."),
    "T": _glyph("###", ".#.", ".#.", ".#.", ".#."),
    "U": _glyph("#.#", "#.#", "#.#", "#.#", "###"),
    "V": _glyph("#.#", "#.#", "#.#", "#.#", ".#."),
    "W": _glyph("#.#", "#.#", "###", "###", "#.#"),
    "X": _glyph("#.#", "#.#", ".#.", "#.#", "#.#"),
    "Y": _glyph("#.#", "#.#", ".#.", ".#.", ".#."),
    "Z": _glyph("###", "..#", ".#.", "#..", "###"),
    "0": _glyph("###", "#.#", "#.#", "#.#", "###"),
    "1": _glyph(".#.", "##.", ".#.", ".#.", "###"),
    "2": _glyph("##.", "..#", ".#.", "#..", "###"),
    "3": _glyph("##.", "..#", ".#.", "..#", "##."),
    "4": _glyph("#.#", "#.#", "###", "..#", "..#"),
    "5": _glyph("###", "#..", "##.", "..#", "##."),
    "6": _glyph(".##", "#..", "###", "#.#", "###"),
    "7": _glyph("###", "..#", ".#.", ".#.", ".#."),
    "8": _glyph("###", "#.#", "###", "#.#", "###"),
    "9": _glyph("###", "#.#", "###", "..#", "##."),
    "!": _glyph(".#.", ".#.", ".#.", "...", ".#."),
    '"': _glyph("#.#", "#.#", "...", "...", "..."),
    "#": _glyph("#.#", "###", "#.#", "###", "#.#"),
    "$": _glyph(".#.", "###", "##.", ".##", ".#."),
    "%": _glyph("#.#", "..#", ".#.", "#..", "#.#"),
    "&": _glyph(".#.", "#.#", ".#.", "#.#", ".##"),
    "'": _glyph(".#.", ".#.", "...", "...", "..."),
    "(": _glyph("..#", ".#.", ".#.", ".#.", "..#"),
    ")": _glyph("#..", ".#.", ".#.", ".#.", "#.."),
    "*": _glyph("...", "#.#", ".#.", "#.#", "..."),
    "+": _glyph("...", ".#.", "###", ".#.", "..."),
    ",": _glyph("...", "...", "...", ".#.", "#.."),
    "-": _glyph("...", "...", "###", "...", "..."),
    ".": _glyph("...", "...", "...", "...", ".#."),
    "/": _glyph("..#", "..#", ".#.", "#..", "#.."),
    ":": _glyph("...", ".#.", "...", ".#.", "..."),
    ";": _glyph("...", ".#.", "...", ".#.", "#.."),
    "<": _glyph("..#", ".#.", "#..", ".#.", "..#"),
    "=": _glyph("...", "###", "...", "###", "..."),
    ">": _glyph("#..", ".#.", "..#", ".#.", "#.."),
    "?": _glyph("##.", "..#", ".#.", "...", ".#."),
    "@": _glyph(".#.", "#.#", "###", "#..", ".##"),
    "[": _glyph("##.", "#..", "#..", "#..", "##."),
    "\\": _glyph("#..", "#..", ".#.", "..#", "..#"),
    "]": _glyph(".##", "..#", "..#", "..#", ".##"),
    "^": _glyph(".#.", "#.#", "...", "...", "..."),
    "_": _glyph("...", "...", "...", "...", "###"),
    "`": _glyph("#..", ".#.", "...", "...", "..."),
    "{": _glyph(".##", ".#.", "#..", ".#.", ".##"),
    "|": _glyph(".#.", ".#.", ".#.", ".#.", ".#."),
    "}": _glyph("##.", ".#.", "..#", ".#.", "##."),
    "~": _glyph("...", ".##", "##.", "...", "..."),
}


def _bold_glyph(glyph: Glyph) -> Glyph:
    """Embolden a glyph one cell to the right without platform font APIs."""
    bold_rows: list[str] = []
    for row in glyph:
        cells = ["."] * len(row)
        for x, value in enumerate(row):
            if value == "#":
                cells[x] = "#"
                cells[min(len(cells) - 1, x + 1)] = "#"
        bold_rows.append("".join(cells))
    return tuple(bold_rows)


def _validated_font(
    font_id: str,
    name: str,
    raw_glyphs: Mapping[str, Glyph],
    *,
    fallback_character: str | None = "?",
    fold_case: bool = True,
) -> BitmapFont:
    if not font_id or not name or not raw_glyphs:
        raise ValueError("bitmap fonts require an id, name, and glyphs")
    heights = {len(glyph) for glyph in raw_glyphs.values()}
    if len(heights) != 1:
        raise ValueError(f"{font_id} glyphs must have one shared height")
    height = next(iter(heights))
    frozen: dict[str, Glyph] = {}
    for character, glyph in raw_glyphs.items():
        if len(character) != 1:
            raise ValueError(f"{font_id} glyph keys must be one character")
        widths = {len(row) for row in glyph}
        if len(widths) != 1 or not widths or next(iter(widths)) < 1:
            raise ValueError(f"{font_id} glyph {character!r} is not rectangular")
        if any(set(row) - {".", "#"} for row in glyph):
            raise ValueError(
                f"{font_id} glyph {character!r} contains invalid pixels"
            )
        frozen[character] = tuple(glyph)
    if (
        fallback_character is not None
        and fallback_character not in frozen
    ):
        raise ValueError(
            f"{font_id} does not provide its "
            f"{fallback_character!r} fallback glyph"
        )
    return BitmapFont(
        id=font_id,
        name=name,
        height=height,
        glyphs=MappingProxyType(frozen),
        fallback_character=fallback_character,
        fold_case=fold_case,
    )


ORIGINAL_6ROW = _validated_font(
    DEFAULT_FONT_ID,
    "Original Printer 5×6",
    {**_ORIGINAL_6ROW_RAW, **_ORIGINAL_6ROW_ADDITIONS},
    fallback_character=None,
    fold_case=False,
)
CLASSIC_5X7 = _validated_font(
    "classic_5x7",
    "Classic Block 5×7",
    _CLASSIC_5X7_RAW,
)
COMPACT_3X5 = _validated_font(
    "compact_3x5",
    "Compact Block 3×5",
    _COMPACT_3X5_RAW,
)
BOLD_5X7 = _validated_font(
    "bold_5x7",
    "Bold Block 5×7",
    {character: _bold_glyph(glyph) for character, glyph in _CLASSIC_5X7_RAW.items()},
)

FONTS: tuple[BitmapFont, ...] = (
    ORIGINAL_6ROW,
    CLASSIC_5X7,
    COMPACT_3X5,
    BOLD_5X7,
)
FONT_IDS: tuple[str, ...] = tuple(font.id for font in FONTS)
FONT_NAMES: tuple[str, ...] = tuple(font.name for font in FONTS)
_FONTS_BY_ID = MappingProxyType({font.id: font for font in FONTS})


_CHARACTER_ALIASES = MappingProxyType(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2022": "*",
        "\u00b7": ".",
        "\u2026": ".",
    }
)


def list_fonts() -> tuple[BitmapFont, ...]:
    """Return the font registry in stable UI order."""
    return FONTS


def get_font(font_id: str) -> BitmapFont:
    """Resolve a font id or raise a user-facing error."""
    try:
        return _FONTS_BY_ID[font_id]
    except KeyError as error:
        choices = ", ".join(FONT_IDS)
        raise UnknownFontError(
            f"Unknown text font {font_id!r}. Available fonts: {choices}."
        ) from error


def font_id_from_name(name: str) -> str:
    """Resolve a display name selected by a UI back to its stable font id."""
    for font in FONTS:
        if font.name == name:
            return font.id
    choices = ", ".join(FONT_NAMES)
    raise UnknownFontError(
        f"Unknown text font name {name!r}. Available fonts: {choices}."
    )


def _resolve_character(
    character: str,
    glyphs: Mapping[str, Glyph],
    *,
    fold_case: bool,
) -> str | None:
    if character in glyphs:
        return character
    alias = _CHARACTER_ALIASES.get(character)
    if alias in glyphs:
        return alias
    if fold_case:
        uppercase = character.upper()
        if len(uppercase) == 1 and uppercase in glyphs:
            return uppercase
    decomposed = unicodedata.normalize("NFKD", character)
    for candidate in decomposed:
        if unicodedata.combining(candidate):
            continue
        if candidate in glyphs:
            return candidate
        if fold_case:
            uppercase = candidate.upper()
            if len(uppercase) == 1 and uppercase in glyphs:
                return uppercase
        break
    return None


def _normalized_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _validated_nonnegative_int(
    label: str,
    value: int,
    *,
    minimum: int = 0,
    maximum: int = MAX_SPACING,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TextRenderError(f"{label} must be a whole number.")
    if not minimum <= value <= maximum:
        raise TextRenderError(
            f"{label} must be between {minimum} and {maximum}."
        )
    return value


def validate_text(
    text: str,
    *,
    font_id: str = DEFAULT_FONT_ID,
) -> tuple[TextIssue, ...]:
    """Return every unsupported character with a 1-based line/column."""
    if not isinstance(text, str):
        raise TextRenderError("Text must be a string.")
    font = get_font(font_id)
    normalized = _normalized_newlines(text)
    issues: list[TextIssue] = []
    line = column = 1
    for index, character in enumerate(normalized):
        if character == "\n":
            line += 1
            column = 1
            continue
        if character == "\t" or character.isspace():
            column += 1
            continue
        if font.resolved_character(character) is None:
            issues.append(TextIssue(index, line, column, character))
        column += 1
    return tuple(issues)


def render_text(
    text: str,
    *,
    font_id: str = DEFAULT_FONT_ID,
    letter_spacing: int = DEFAULT_LETTER_SPACING,
    word_spacing: int = DEFAULT_WORD_SPACING,
    line_spacing: int = DEFAULT_LINE_SPACING,
    tab_size: int = DEFAULT_TAB_SIZE,
    unsupported: str = UNSUPPORTED_ERROR,
) -> RenderedText:
    """Render text into a stable, sparse, origin-normalized bitmap.

    Letter spacing is inserted between every neighboring source-character
    cell, including spaces. A source space owns ``word_spacing`` blank cells;
    tabs act as ``tab_size`` consecutive spaces. New lines advance by the font
    height plus ``line_spacing``.
    """
    if not isinstance(text, str):
        raise TextRenderError("Text must be a string.")
    font = get_font(font_id)
    letter_spacing = _validated_nonnegative_int(
        "Letter spacing", letter_spacing
    )
    word_spacing = _validated_nonnegative_int(
        "Word spacing", word_spacing
    )
    line_spacing = _validated_nonnegative_int(
        "Line spacing", line_spacing
    )
    tab_size = _validated_nonnegative_int(
        "Tab size",
        tab_size,
        minimum=1,
        maximum=MAX_TAB_SIZE,
    )
    if unsupported not in UNSUPPORTED_POLICIES:
        raise TextRenderError(
            "Unsupported-character policy must be 'error' or 'replace'."
        )

    normalized = _normalized_newlines(text)
    issues = validate_text(normalized, font_id=font_id)
    if issues and (
        unsupported == UNSUPPORTED_ERROR
        or font.fallback_character is None
    ):
        raise UnsupportedCharacterError(issues)

    pixels: set[Pixel] = set()
    x = 0
    y = 0
    previous_was_character = False
    glyph_count = 0
    replacement_count = 0
    line_widths: list[int] = []

    for character in normalized:
        if character == "\n":
            line_widths.append(x)
            x = 0
            y += font.height + line_spacing
            previous_was_character = False
            continue

        if character == "\t":
            for _index in range(tab_size):
                if previous_was_character:
                    x += letter_spacing
                x += word_spacing
                previous_was_character = True
            continue
        if character.isspace():
            if previous_was_character:
                x += letter_spacing
            x += word_spacing
            previous_was_character = True
            continue

        resolved = font.resolved_character(character)
        if resolved is None:
            # The preflight above guarantees a fallback exists in replace mode.
            assert font.fallback_character is not None
            resolved = font.fallback_character
            replacement_count += 1
        glyph = font.glyphs[resolved]
        if previous_was_character:
            x += letter_spacing
        for row_offset, row in enumerate(glyph):
            for column_offset, value in enumerate(row):
                if value == "#":
                    pixels.add((x + column_offset, y + row_offset))
        x += len(glyph[0])
        glyph_count += 1
        previous_was_character = True

    line_widths.append(x)
    line_count = len(line_widths)
    layout_width = max(line_widths, default=0)
    layout_height = (
        line_count * font.height + (line_count - 1) * line_spacing
    )

    if pixels:
        min_x = min(pixel[0] for pixel in pixels)
        min_y = min(pixel[1] for pixel in pixels)
        max_x = max(pixel[0] for pixel in pixels)
        max_y = max(pixel[1] for pixel in pixels)
        normalized_pixels = tuple(
            sorted(
                ((pixel_x - min_x, pixel_y - min_y) for pixel_x, pixel_y in pixels),
                key=lambda pixel: (pixel[1], pixel[0]),
            )
        )
        width = max_x - min_x + 1
        height = max_y - min_y + 1
    else:
        normalized_pixels = ()
        width = height = 0

    metrics = TextMetrics(
        font_id=font.id,
        font_name=font.name,
        width=width,
        height=height,
        layout_width=layout_width,
        layout_height=layout_height,
        pixel_count=len(normalized_pixels),
        line_count=line_count,
        character_count=len(normalized),
        glyph_count=glyph_count,
        replacement_count=replacement_count,
        line_widths=tuple(line_widths),
    )
    return RenderedText(normalized_pixels, metrics)


__all__ = [
    "BOLD_5X7",
    "CLASSIC_5X7",
    "COMPACT_3X5",
    "DEFAULT_FONT_ID",
    "DEFAULT_LETTER_SPACING",
    "DEFAULT_LINE_SPACING",
    "DEFAULT_TAB_SIZE",
    "DEFAULT_WORD_SPACING",
    "FONTS",
    "FONT_IDS",
    "FONT_NAMES",
    "ORIGINAL_6ROW",
    "BitmapFont",
    "RenderedText",
    "TextIssue",
    "TextMetrics",
    "TextRenderError",
    "UnknownFontError",
    "UnsupportedCharacterError",
    "font_id_from_name",
    "get_font",
    "list_fonts",
    "render_text",
    "validate_text",
]
