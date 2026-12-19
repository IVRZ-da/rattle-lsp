"""Tree-sitter parser access for the Rattle grammar (tree-sitter-rattle)."""

from __future__ import annotations

from functools import lru_cache
from typing import Any


class GrammarUnavailable(RuntimeError):
    """tree-sitter-rattle is not installed or cannot be loaded."""


@lru_cache(maxsize=1)
def get_language() -> Any:
    try:
        import tree_sitter_rattle
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch in tests
        raise GrammarUnavailable(
            "tree-sitter-rattle ist nicht installiert. "
            "Installiere das Wheel (z. B. aus dem GitHub-Release von "
            "IVRZ-da/tree-sitter-rattle) in die Umgebung des Servers."
        ) from exc
    from tree_sitter import Language

    return Language(tree_sitter_rattle.language())


@lru_cache(maxsize=1)
def get_parser() -> Any:
    from tree_sitter import Parser

    return Parser(get_language())


def parse_bytes(source: bytes, old_tree: Any = None) -> Any:
    """Parse UTF-8 source bytes and return a tree-sitter Tree.

    When *old_tree* is given (after ``tree.edit(...)``) tree-sitter reuses the
    unchanged subtrees of the previous parse.
    """
    parser = get_parser()
    if old_tree is not None:
        return parser.parse(source, old_tree)
    return parser.parse(source)
