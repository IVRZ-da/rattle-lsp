"""Text positions: UTF-16 LSP positions <-> Python character indices <-> UTF-8 bytes."""

from __future__ import annotations

import re
from typing import List, Optional

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _utf16_len(text: str) -> int:
    """Length of *text* in UTF-16 code units (LSP default)."""
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def _index_from_utf16(line_text: str, character: int) -> int:
    """Convert a UTF-16 column into a Python character index within *line_text*."""
    if character <= 0:
        return 0
    units = 0
    for i, ch in enumerate(line_text):
        width = 2 if ord(ch) > 0xFFFF else 1
        if units + width > character:
            return i
        units += width
        if units == character:
            return i + 1
    return len(line_text)


def _utf16_column(line_text: str, char_index: int) -> int:
    return _utf16_len(line_text[:char_index])


def _index_from_utf8(line_text: str, byte_offset: int) -> int:
    if byte_offset <= 0:
        return 0
    seen = 0
    for i, ch in enumerate(line_text):
        width = len(ch.encode("utf-8"))
        if seen + width > byte_offset:
            return i
        seen += width
        if seen == byte_offset:
            return i + 1
    return len(line_text)


class Document:
    """One text document with byte/position conversion helpers."""

    def __init__(self, text: str, path: Optional[str] = None):
        self.text = text
        self.path = path
        self.lines: List[str] = text.split("\n")
        self._line_starts: List[int] = []
        self._line_byte_starts: List[int] = []
        char_off = 0
        byte_off = 0
        for line in self.lines:
            self._line_starts.append(char_off)
            self._line_byte_starts.append(byte_off)
            char_off += len(line) + 1  # "\n" is one char
            byte_off += len(line.encode("utf-8")) + 1
        self.source_bytes: bytes = text.encode("utf-8")

    # -- line helpers ------------------------------------------------------
    @property
    def line_count(self) -> int:
        return len(self.lines)

    def line_text(self, line: int) -> str:
        if line < 0 or line >= len(self.lines):
            return ""
        return self.lines[line]

    def line_byte_start(self, line: int) -> int:
        if line < 0:
            return 0
        if line >= len(self._line_byte_starts):
            return len(self.source_bytes)
        return self._line_byte_starts[line]

    # -- position conversion ----------------------------------------------
    def position_to_byte(self, line: int, character: int) -> int:
        if line < 0:
            return 0
        if line >= len(self.lines):
            return len(self.source_bytes)
        line_text = self.lines[line]
        char_index = _index_from_utf16(line_text, character)
        return self._line_byte_starts[line] + len(
            line_text[:char_index].encode("utf-8")
        )

    def byte_to_position(self, byte_offset: int) -> dict:
        byte_offset = max(0, min(byte_offset, len(self.source_bytes)))
        # binary search over line byte starts
        lo, hi = 0, len(self._line_byte_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._line_byte_starts[mid] <= byte_offset:
                lo = mid
            else:
                hi = mid - 1
        line = lo
        if line >= len(self.lines):
            line = len(self.lines) - 1
        in_line = byte_offset - self._line_byte_starts[line]
        line_text = self.lines[line]
        char_index = _index_from_utf8(line_text, in_line)
        return {"line": line, "character": _utf16_column(line_text, char_index)}

    def range_from_bytes(self, start_byte: int, end_byte: int) -> dict:
        return {
            "start": self.byte_to_position(start_byte),
            "end": self.byte_to_position(end_byte),
        }

    def word_at(self, line: int, character: int) -> Optional[dict]:
        """Identifier under the cursor: {"name", "start_byte", "end_byte", "range"}.

        Returns None when the cursor is not on an identifier character.
        Callers still need to exclude hits inside comments/strings/antt blocks
        using the syntax tree.
        """
        if line < 0 or line >= len(self.lines):
            return None
        line_text = self.lines[line]
        idx = _index_from_utf16(line_text, character)
        if idx >= len(line_text) or not (line_text[idx].isalnum() or line_text[idx] == "_"):
            idx -= 1
        if idx < 0 or not (line_text[idx].isalnum() or line_text[idx] == "_"):
            return None
        start = idx
        while start > 0 and (line_text[start - 1].isalnum() or line_text[start - 1] == "_"):
            start -= 1
        end = idx + 1
        while end < len(line_text) and (line_text[end].isalnum() or line_text[end] == "_"):
            end += 1
        name = line_text[start:end]
        if not _IDENT_RE.fullmatch(name):
            return None
        start_byte = self._line_byte_starts[line] + len(
            line_text[:start].encode("utf-8")
        )
        end_byte = start_byte + len(name.encode("utf-8"))
        return {
            "name": name,
            "start_byte": start_byte,
            "end_byte": end_byte,
            "range": self.range_from_bytes(start_byte, end_byte),
        }
