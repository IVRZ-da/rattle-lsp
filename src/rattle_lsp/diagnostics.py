"""Syntax diagnostics and lightweight hints from tree-sitter trees."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import scopes
from .text import Document

MAX_DIAGNOSTICS = 50

_EXPECTED_LABELS: Dict[str, str] = {
    ";": "';'",
    ",": "','",
    ")": "')'",
    "(": "'('",
    "{": "'{'",
    "}": "'}'",
    "[": "'['",
    "]": "']'",
    "->": "'->'",
    ":": "':'",
    "::": "'::'",
    "=": "'='",
    "identifier": "an identifier",
    "type_identifier": "a type name",
    "primitive_type": "a primitive type",
    "string_literal": "a string literal",
    "integer_literal": "an integer literal",
    "block": "a block",
    "parameters": "a parameter list",
    "declaration_list": "a declaration list",
}


def _expected_label(token_type: str) -> str:
    return _EXPECTED_LABELS.get(token_type, token_type.replace("_", " "))


def _range(document: Document, start_byte: int, end_byte: int) -> Dict[str, Any]:
    return document.range_from_bytes(
        min(start_byte, len(document.source_bytes)),
        min(max(end_byte, start_byte), len(document.source_bytes)),
    )


def _iter_nodes(root: Any) -> Iterator[Any]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        children = node.named_children
        for child in reversed(children):
            stack.append(child)


def _syntax_diagnostics(document: Document, root: Any) -> List[Dict[str, Any]]:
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
                    "message": f"syntax error: expected {_expected_label(node.type)}",
                }
            )
            return
        child_inside_error = inside_error
        if node.type == "ERROR":
            if not inside_error:
                end = node.end_byte if node.end_byte > node.start_byte else node.start_byte + 1
                diagnostics.append(
                    {
                        "range": _range(document, node.start_byte, end),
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


def _is_mut_binding(document: Document, binding: scopes.LocalBinding) -> bool:
    current = binding.node
    while current is not None and current.type != "let_declaration":
        if current.type == "mut_pattern":
            return True
        current = current.parent
    prefix = document.source_bytes[
        max(0, binding.decl_start - 8) : binding.decl_start
    ].decode("utf-8", "replace")
    return bool(re.search(r"\bmut\s+$", prefix))


def _is_reassigned(
    root: Any,
    document: Document,
    bindings: List[scopes.LocalBinding],
    binding: scopes.LocalBinding,
) -> bool:
    source = document.source_bytes
    for node in _iter_nodes(root):
        if node.type in ("assignment_expression", "compound_assignment_expr"):
            left = node.child_by_field_name("left")
            if left is None or left.type not in scopes.IDENTIFIER_TYPES:
                continue
            text = source[left.start_byte : left.end_byte].decode("utf-8", "replace")
            if text == binding.name and scopes.resolve_binding(
                bindings, binding.name, left.start_byte
            ) == binding:
                return True
        elif node.type == "reference_expression":
            value = node.child_by_field_name("value")
            mutable = node.child_by_field_name("mutable") or any(
                child.type == "mutable_specifier" for child in node.children
            )
            if mutable and value is not None and value.type in scopes.IDENTIFIER_TYPES:
                text = source[value.start_byte : value.end_byte].decode(
                    "utf-8", "replace"
                )
                if text == binding.name and scopes.resolve_binding(
                    bindings, binding.name, value.start_byte
                ) == binding:
                    return True
    return False


def _hint(
    document: Document,
    start_byte: int,
    end_byte: int,
    code: str,
    message: str,
) -> Dict[str, Any]:
    return {
        "range": _range(document, start_byte, end_byte),
        "severity": 4,
        "source": "rattle-lsp",
        "code": code,
        "message": message,
        "tags": [1],  # DiagnosticTag.Unnecessary
    }


def _imported_names(argument: Any) -> List[Tuple[str, Any]]:
    collected: List[Tuple[str, Any]] = []

    def collect(node: Any) -> None:
        node_type = node.type
        if node_type == "use_wildcard":
            return
        if node_type == "use_as_clause":
            alias = node.child_by_field_name("alias")
            if alias is None:
                ids = [c for c in node.named_children if c.type in scopes.IDENTIFIER_TYPES]
                alias = ids[-1] if ids else None
            if alias is not None and alias.text is not None:
                collected.append((alias.text.decode("utf-8", "replace"), alias))
            return
        if node_type == "use_list":
            for child in node.named_children:
                collect(child)
            return
        if node_type == "scoped_use_list":
            listing = node.child_by_field_name("list")
            if listing is not None:
                collect(listing)
            return
        if node_type == "scoped_identifier":
            name = node.child_by_field_name("name")
            if name is None:
                ids = [c for c in node.named_children if c.type in scopes.IDENTIFIER_TYPES]
                name = ids[-1] if ids else None
            if name is not None and name.text is not None:
                collected.append((name.text.decode("utf-8", "replace"), name))
            return
        if node_type in scopes.IDENTIFIER_TYPES and node.text is not None:
            collected.append((node.text.decode("utf-8", "replace"), node))
            return
        for child in node.named_children:
            collect(child)

    collect(argument)
    return [(name, node) for name, node in collected if name]


def _hints(document: Document, root: Any) -> List[Dict[str, Any]]:
    hints: List[Dict[str, Any]] = []
    source = document.source_bytes
    bindings = scopes.collect_local_bindings(root, source)

    for binding in bindings:
        if binding.kind != "let" or not binding.name or binding.name.startswith("_"):
            continue
        occurrences = scopes.binding_occurrences(root, source, bindings, binding)
        decl_nodes = binding.nodes or (
            (binding.node,) if binding.node is not None else ()
        )
        is_unused = len(occurrences) <= len(decl_nodes)
        anchor = decl_nodes[0] if decl_nodes else binding.node
        if anchor is None:
            continue
        if is_unused:
            hints.append(
                _hint(
                    document,
                    anchor.start_byte,
                    anchor.end_byte,
                    "unused-variable",
                    f"unused variable `{binding.name}`",
                )
            )
            continue
        if _is_mut_binding(document, binding) and not _is_reassigned(
            root, document, bindings, binding
        ):
            hints.append(
                _hint(
                    document,
                    anchor.start_byte,
                    anchor.end_byte,
                    "unused-mut",
                    f"`{binding.name}` does not need to be mutable",
                )
            )

    use_spans: List[Tuple[int, int]] = []
    arguments: List[Any] = []
    for node in _iter_nodes(root):
        if node.type == "use_declaration":
            use_spans.append((node.start_byte, node.end_byte))
            argument = node.child_by_field_name("argument")
            if argument is not None:
                arguments.append(argument)
    if arguments:
        counts: Dict[str, int] = {}
        for node in _iter_nodes(root):
            if node.type not in scopes.IDENTIFIER_TYPES:
                continue
            if any(start <= node.start_byte < end for start, end in use_spans):
                continue
            text = source[node.start_byte : node.end_byte].decode("utf-8", "replace")
            counts[text] = counts.get(text, 0) + 1
        for argument in arguments:
            for name, node in _imported_names(argument):
                if not name or name.startswith("_") or name in ("self", "super", "crate"):
                    continue
                if counts.get(name, 0) == 0:
                    hints.append(
                        _hint(
                            document,
                            node.start_byte,
                            node.end_byte,
                            "unused-import",
                            f"unused import `{name}`",
                        )
                    )
    return hints


def collect_syntax_diagnostics(
    document: Document, root: Any, *, include_hints: bool = True
) -> List[Dict[str, Any]]:
    """Return LSP diagnostics: syntax errors plus unused/mut/import hints."""
    diagnostics = _syntax_diagnostics(document, root)
    if include_hints and len(diagnostics) < MAX_DIAGNOSTICS:
        for hint in _hints(document, root):
            if len(diagnostics) >= MAX_DIAGNOSTICS:
                break
            diagnostics.append(hint)
    return diagnostics
