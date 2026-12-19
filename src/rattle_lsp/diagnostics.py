"""Syntax diagnostics from tree-sitter ERROR / MISSING nodes."""

from __future__ import annotations

from typing import Any, Dict, List

from .text import Document

MAX_DIAGNOSTICS = 50


def collect_syntax_diagnostics(document: Document, root: Any) -> List[Dict[str, Any]]:
    """Return LSP diagnostic dicts (severity 1 = Error) for syntax errors."""
    diagnostics: List[Dict[str, Any]] = []

    def visit(node: Any, inside_error: bool) -> None:
        if len(diagnostics) >= MAX_DIAGNOSTICS:
            return
        if node.is_missing:
            byte = min(node.start_byte, len(document.source_bytes))
            diagnostics.append(
                {
                    "range": document.range_from_bytes(byte, byte),
                    "severity": 1,
                    "source": "rattle-lsp",
                    "code": "syntax",
                    "message": f"syntax error: expected {node.type!r}",
                }
            )
            return
        child_inside_error = inside_error
        if node.type == "ERROR":
            if not inside_error:
                end = node.end_byte if node.end_byte > node.start_byte else node.start_byte + 1
                end = min(end, len(document.source_bytes))
                diagnostics.append(
                    {
                        "range": document.range_from_bytes(
                            min(node.start_byte, len(document.source_bytes)), end
                        ),
                        "severity": 1,
                        "source": "rattle-lsp",
                        "code": "syntax",
                        "message": "syntax error",
                    }
                )
            child_inside_error = True
        for child in node.children:
            visit(child, child_inside_error)

    visit(root, False)
    return diagnostics
