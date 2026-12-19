"""Symbol extraction from Rattle tree-sitter syntax trees."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .text import Document

# --- LSP SymbolKind numbers ------------------------------------------------
MODULE = 2
CLASS = 5
METHOD = 6
FIELD = 8
ENUM = 10
INTERFACE = 11
FUNCTION = 12
VARIABLE = 13
CONSTANT = 14
STRUCT = 23
ENUM_MEMBER = 22

ITEM_SPECS: Dict[str, Tuple[str, int]] = {
    "function_item": ("function", FUNCTION),
    "function_signature_item": ("function", FUNCTION),
    "struct_item": ("struct", STRUCT),
    "union_item": ("struct", STRUCT),
    "enum_item": ("enum", ENUM),
    "trait_item": ("trait", INTERFACE),
    "impl_item": ("impl", CLASS),
    "mod_item": ("module", MODULE),
    "type_item": ("type", CLASS),
    "const_item": ("const", CONSTANT),
    "static_item": ("static", CONSTANT),
    "macro_definition": ("macro", FUNCTION),
    "ghost_item": ("ghost", CONSTANT),
}

IDENTIFIER_NODE_TYPES = frozenset(
    {
        "identifier",
        "type_identifier",
        "field_identifier",
        "shorthand_field_identifier",
    }
)

NON_CODE_NODE_TYPES = frozenset(
    {
        "line_comment",
        "block_comment",
        "doc_comment",
        "string_literal",
        "raw_string_literal",
        "char_literal",
        "byte_literal",
        "antt_block",
    }
)

_COMMENT_NODE_TYPES = frozenset({"line_comment", "block_comment", "doc_comment"})


@dataclass
class Definition:
    name: str
    kind: int
    kind_name: str
    file: str
    range: Dict[str, Any]
    selection_range: Dict[str, Any]
    start_byte: int
    name_start_byte: int
    name_end_byte: int
    detail: str = ""
    signature: str = ""
    doc: str = ""
    container: str = ""
    children: List["Definition"] = field(default_factory=list)

    def to_document_symbol(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "range": self.range,
            "selectionRange": self.selection_range,
        }
        if self.detail:
            data["detail"] = self.detail
        if self.children:
            data["children"] = [c.to_document_symbol() for c in self.children]
        return data

    def to_symbol_information(self, uri: str) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "location": {"uri": uri, "range": self.selection_range},
        }
        if self.container:
            data["containerName"] = self.container
        return data


def text_of(source: bytes, node: Any) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _name_node(node: Any) -> Optional[Any]:
    name = node.child_by_field_name("name")
    if name is not None:
        return name
    for child in node.named_children:
        if child.type in ("identifier", "type_identifier"):
            return child
    return None


def _signature_of(source: bytes, node: Any) -> str:
    body = node.child_by_field_name("body")
    end = node.end_byte
    if body is not None and body.start_byte > node.start_byte:
        end = body.start_byte
    raw = source[node.start_byte : end].decode("utf-8", "replace")
    lines = [line.rstrip() for line in raw.splitlines()]
    return "\n".join(lines).strip()


def _doc_before(source: bytes, node: Any) -> str:
    parts: List[str] = []
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type in _COMMENT_NODE_TYPES:
        parts.append(text_of(source, sibling).strip())
        sibling = sibling.prev_named_sibling
    return "\n".join(reversed(parts)).strip()


def _make_definition(
    document: Document,
    source: bytes,
    node: Any,
    name_node: Any,
    kind_name: str,
    kind: int,
    container: str = "",
) -> Definition:
    return Definition(
        name=text_of(source, name_node),
        kind=kind,
        kind_name=kind_name,
        file=document.path or "",
        range=document.range_from_bytes(node.start_byte, node.end_byte),
        selection_range=document.range_from_bytes(name_node.start_byte, name_node.end_byte),
        start_byte=node.start_byte,
        name_start_byte=name_node.start_byte,
        name_end_byte=name_node.end_byte,
        detail=kind_name,
        signature=_signature_of(source, node),
        doc=_doc_before(source, node),
        container=container,
    )


def _extract_members(
    document: Document,
    source: bytes,
    body: Any,
    container: str,
) -> List[Definition]:
    members: List[Definition] = []
    if body is None:
        return members
    for child in body.named_children:
        if child.type == "field_declaration":
            name = _name_node(child)
            if name is None:
                continue
            members.append(
                _make_definition(document, source, child, name, "field", FIELD, container)
            )
        elif child.type == "enum_variant":
            name = child.child_by_field_name("name") or _name_node(child)
            if name is None:
                continue
            variant = _make_definition(
                document, source, child, name, "variant", ENUM_MEMBER, container
            )
            variant_body = child.child_by_field_name("body")
            if variant_body is not None:
                variant.children = _extract_members(
                    document, source, variant_body, f"{container}::{variant.name}"
                )
            members.append(variant)
    return members


def _extract_items(
    document: Document,
    source: bytes,
    container_node: Any,
    in_impl: bool,
    container_name: str = "",
    flat: Optional[List[Definition]] = None,
) -> List[Definition]:
    result: List[Definition] = []
    for child in container_node.named_children:
        spec = ITEM_SPECS.get(child.type)
        if spec is None:
            continue
        kind_name, kind = spec
        if in_impl and child.type in ("function_item", "function_signature_item"):
            kind_name, kind = "method", METHOD
        name = _name_node(child)
        if name is None:
            continue
        defn = _make_definition(
            document, source, child, name, kind_name, kind, container_name
        )
        body = child.child_by_field_name("body")
        if body is not None:
            if child.type in ("struct_item", "union_item", "enum_item"):
                defn.children = _extract_members(
                    document, source, body, f"{container_name}::{defn.name}".strip(":")
                )
            elif child.type in ("impl_item", "trait_item", "mod_item"):
                nested_container = child.type in ("impl_item", "trait_item")
                defn.children = _extract_items(
                    document,
                    source,
                    body,
                    in_impl=nested_container,
                    container_name=defn.name,
                    flat=flat,
                )
        result.append(defn)
        if flat is not None:
            flat.append(defn)
            for sub in _flatten(defn):
                flat.append(sub)
    return result


def _flatten(defn: Definition) -> Iterable[Definition]:
    for child in defn.children:
        yield child
        yield from _flatten(child)


def extract_definitions(
    document: Document, root: Any
) -> Tuple[List[Definition], List[Definition]]:
    """Extract all item definitions.

    Returns ``(top_level, flat)``: the nested outline tree and every definition
    (including members and methods) in one flat list.
    """
    flat: List[Definition] = []
    top = _extract_items(document, document.source_bytes, root, in_impl=False, flat=flat)
    return top, flat


def iter_nodes(root: Any) -> Iterable[Any]:
    """Pre-order iteration over all *named* nodes in the tree."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        children = node.named_children
        for child in reversed(children):
            stack.append(child)


def is_code_position(root: Any, start_byte: int, end_byte: int) -> bool:
    """False when the byte range lies inside a comment, string or AnTT block."""
    node = root.descendant_for_byte_range(start_byte, max(end_byte, start_byte + 1))
    if node is None:
        return False
    current = node
    while current is not None:
        if current.type in NON_CODE_NODE_TYPES:
            return False
        current = current.parent
    return True


def identifier_nodes(root: Any, source: bytes, name: bytes) -> Iterable[Any]:
    """Yield identifier nodes in *root* whose text equals *name*."""
    for node in iter_nodes(root):
        if node.type in IDENTIFIER_NODE_TYPES and (
            source[node.start_byte : node.end_byte] == name
        ):
            yield node
