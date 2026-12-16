"""Coco's markdown answer on a terminal: per finished line, wrapped between words, ANSI styles only.

Each line goes through `safe` (clean and redact) before it is parsed, so styles are added only
to text that is already safe to print.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

BOLD, BOLD_OFF = "\x1b[1m", "\x1b[22m"
ITALIC, ITALIC_OFF = "\x1b[3m", "\x1b[23m"
CODE, CODE_OFF = "\x1b[36m", "\x1b[39m"
DIM, DIM_OFF = "\x1b[2m", "\x1b[22m"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*$")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
_RULE = re.compile(r"^ {0,3}([-*_])(?: *\1){2,} *$")
_QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_CELL = re.compile(r"(?<!\\)\|")
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")  # CommonMark: closes on a run of the same length
_KEPT = re.compile(r"\x02(\d+)\x03")  # a code span, kept out of the emphasis parser: never in clean text
_INLINE = re.compile(
    r"(?<!\*)\*\*(?![\s*])(?P<bold>.+?)(?<![\s*])\*\*(?!\*)"  # a run of 3 stars (a redacted value) stays
    r"|(?<![*\w])\*(?![\s*])(?P<italic>.+?)(?<![\s*])\*(?![*\w])"
    r"|\[(?P<label>[^\]]+)\]\((?P<url>[^)\s]+)\)"
)
_MIN_WIDTH = 20
_SPACE, _TAB = "\x00", "\x01"  # spaces of inline code: never in clean text, so never split or joined


def _cells(text: str) -> int:
    """Terminal columns of `text`: styles take none, wide characters two."""
    width = 0
    for ch in _ANSI.sub("", text):
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
    return width


def inline(text: str) -> str:
    """Bold, italic, inline code and links; the markers themselves are dropped. Code spans come first."""
    codes: list[str] = []

    def keep(match: re.Match) -> str:
        codes.append(match[2].strip().replace(" ", _SPACE).replace("\t", _TAB))
        return f"\x02{len(codes) - 1}\x03"

    def emphasis(text: str) -> str:
        return _INLINE.sub(one, text)

    def one(match: re.Match) -> str:
        if match["bold"] is not None:
            return f"{BOLD}{emphasis(match['bold'])}{BOLD_OFF}"
        if match["italic"] is not None:
            return f"{ITALIC}{emphasis(match['italic'])}{ITALIC_OFF}"
        label, url = emphasis(match["label"]), match["url"]
        return label if _KEPT.sub(lambda m: codes[int(m[1])], label) == url else f"{label} ({url})"

    shown = emphasis(_CODE_SPAN.sub(keep, text))
    return _KEPT.sub(lambda m: f"{CODE}{codes[int(m[1])]}{CODE_OFF}", shown)


def wrap(text: str, width: int, first: str = "", rest: str = "") -> list[str]:
    """Lines of at most `width` columns, broken only between words; a longer word gets a line of its own."""
    lines: list[str] = []
    line, used, empty = first, _cells(first), True
    for word in text.split():
        size = _cells(word)
        if not empty and used + 1 + size > width:
            lines.append(line)
            line, used, empty = rest, _cells(rest), True
        line, used, empty = (line + word, used + size, False) if empty else (f"{line} {word}", used + 1 + size, False)
    lines.append(line.rstrip() if empty else line)
    return lines


def _split_row(row: str) -> list[str]:
    row = row.strip()
    row = row.removeprefix("|")
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    return [cell.strip().replace("\\|", "|") for cell in _CELL.split(row)]


class Markdown:
    """Feed it the answer as it streams; it returns the finished lines, formatted."""

    def __init__(self, width: Callable[[], int], safe: Callable[[str], str] = lambda text: text) -> None:
        self._width = width
        self._safe = safe
        self._part = ""  # text after the last line break
        self._table: list[str] = []  # rows of a table that has not ended
        self._fence = ""  # the open code fence, "" outside code
        self._indented = False  # in a code block indented by 4 spaces
        self._after_blank = True  # such a block starts only after a blank line

    def feed(self, text: str) -> str:
        *lines, self._part = (self._part + text).split("\n")
        return "".join(self._line(self._safe(line)) for line in lines)

    def flush(self) -> str:
        """An open table and the unfinished line, with no line break at the end; an open code block stays open."""
        part, self._part = self._part, ""
        shown = self._line(self._safe(part)) if part else ""
        shown += self._end_table()
        return shown.removesuffix("\n")

    def finish(self) -> str:
        """The rest of the answer, as `flush`; then the next text starts outside any block."""
        shown = self.flush()
        self._fence, self._indented, self._after_blank = "", False, True
        return shown

    def _columns(self) -> int:
        return max(self._width() or 80, _MIN_WIDTH)

    def _lines(self, lines: list[str]) -> str:
        return "".join(line.replace(_SPACE, " ").replace(_TAB, "\t") + "\n" for line in lines)

    def _line(self, line: str) -> str:
        if self._fence:
            close = _CLOSE.match(line)
            if close and close[1][0] == self._fence[0] and len(close[1]) >= len(self._fence):
                self._fence = ""
                return ""
            return f"  {CODE}{line}{CODE_OFF}\n"
        after_blank, self._after_blank = self._after_blank, not line.strip()
        if line.startswith(("    ", "\t")) and (self._indented or (after_blank and not _ITEM.match(line))):
            self._indented = True
            return f"  {CODE}{line[4:] if line.startswith(' ') else line[1:]}{CODE_OFF}\n"
        self._indented = self._indented and not line.strip()
        if line.lstrip().startswith("|"):
            self._table.append(line)
            return ""
        shown = self._end_table()
        width = self._columns()
        fence = _FENCE.match(line)
        if fence:
            self._fence = fence[1]
            return shown
        if not line.strip():
            return shown + "\n"
        if heading := _HEADING.match(line):
            return shown + self._lines(wrap(f"{BOLD}{inline(heading[1]).replace(BOLD_OFF, BOLD_OFF + BOLD)}{BOLD_OFF}", width))
        if _RULE.match(line):
            return shown + f"{DIM}{'─' * min(width, 40)}{DIM_OFF}\n"
        if quote := _QUOTE.match(line):
            return shown + self._lines(wrap(inline(quote[1]), width, "│ ", "│ "))
        if item := _ITEM.match(line):
            lead, marker = item[1].replace("\t", "    "), item[2]
            marker = "•" if marker in "-*+" else marker
            head = f"{lead}{marker} "
            return shown + self._lines(wrap(inline(item[3]), width, head, " " * _cells(head)))
        return shown + self._lines(wrap(inline(line), width))

    def _end_table(self) -> str:
        rows, self._table = self._table, []
        if len(rows) < 2 or not _SEPARATOR.match(rows[1]):
            return "".join(self._lines(wrap(inline(row), self._columns())) for row in rows)
        head = [inline(cell) for cell in _split_row(rows[0])]
        body = []
        for row in rows[2:]:
            cells = [inline(cell) for cell in _split_row(row)]
            cells = cells[: len(head) - 1] + [" | ".join(cells[len(head) - 1:])] if len(cells) > len(head) else cells
            body.append(cells + [""] * (len(head) - len(cells)))
        sizes = [max(_cells(row[i]) for row in [head, *body]) for i in range(len(head))]
        width = self._columns()
        if sum(sizes) + 2 * (len(sizes) - 1) <= width or not body:
            return self._lines([
                self._grid([f"{BOLD}{cell}{BOLD_OFF}" for cell in head], sizes),
                "  ".join("─" * size for size in sizes),
                *(self._grid(row, sizes) for row in body),
            ])
        records = []
        for row in body:
            record = []
            for label, value in zip(head, row, strict=True):
                first = f"{BOLD}{label}:{BOLD_OFF} " if _cells(label) else ""
                record += wrap(value, width, first, "  ")
            records.append(self._lines(record))
        return "\n".join(records)

    @staticmethod
    def _grid(row: list[str], sizes: list[int]) -> str:
        return "  ".join(cell + " " * (size - _cells(cell)) for cell, size in zip(row, sizes, strict=True)).rstrip()
