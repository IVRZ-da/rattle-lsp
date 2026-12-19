"""LSP feature implementations (navigation, hover, rename, completion, tokens)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import symbols as sym
from .protocol import RpcError
from .symbols import Definition
from .text import Document

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

KEYWORDS: Dict[str, str] = {
    "fn": "Defines a function. Functions may carry `requires`/`ensures` contract clauses.",
    "let": "Local binding statement (`let pattern = value;`).",
    "mut": "Mutable binding (`let mut x = ...`).",
    "pub": "Visibility modifier (public item).",
    "struct": "Struct definition.",
    "enum": "Enum definition.",
    "trait": "Trait definition.",
    "impl": "Implementation block (inherent or trait implementation).",
    "mod": "Module definition.",
    "use": "Import declaration.",
    "type": "Type alias or associated type.",
    "const": "Constant item.",
    "static": "Static item.",
    "if": "Conditional expression.",
    "else": "Alternative branch of an `if` expression.",
    "match": "Pattern matching expression.",
    "for": "Loop / iterator binding.",
    "while": "While loop.",
    "loop": "Infinite loop.",
    "return": "Early return from the current function.",
    "break": "Break out of a loop.",
    "continue": "Continue with the next loop iteration.",
    "unsafe": "Unsafe block or function (verified by Rattle when proved).",
    "as": "Cast / import alias.",
    "in": "Membership / iteration keyword.",
    "ref": "Reference binding in a pattern.",
    "self": "The receiver of a method.",
    "Self": "The implementing type inside an impl block.",
    "super": "Parent module.",
    "crate": "Current crate root.",
    "where": "Where clause with generic bounds.",
    "dyn": "Dynamic dispatch trait object.",
    "move": "Move capture in a closure.",
    "async": "Async function/block modifier.",
    "await": "Await an async expression.",
    "ghost": "Ghost field, parameter, use or item (specification-only code).",
    "logic": "Logic item: a specification-level definition.",
    "level": "Level parameter/declaration for the logic.",
    "prove": "`prove! { ... }` proof block checked by AnTT.",
    "prove!": "Proof block macro checked by AnTT.",
    "requires": "Precondition clause; the AnTT body must hold at every call.",
    "ensures": "Postcondition clause; the AnTT body must hold when the function returns.",
    "always": "Contract clause that always holds (loop/function invariant).",
    "canceled": "Contract clause about cancellation.",
    "panics_only_if": "Contract clause bounding when the function may panic.",
    "total_if": "Contract clause marking a function as total under a condition.",
    "spec": "Specification clause.",
    "do": "`do { ... } finally { ... }` expression.",
    "finally": "Finally block of a `do` expression.",
    "pin": "`&pin` pinned reference modifier.",
    "asm": "Inline assembly function modifier.",
    "safe": "Safe modifier for functions/blocks.",
    "macro_rules": "Declarative macro definition.",
    "macro_rules!": "Declarative macro definition.",
    "true": "Boolean literal `true`.",
    "false": "Boolean literal `false`.",
    "union": "Union definition.",
    "extern": "Foreign item declaration.",
    "const": "Constant item or const pointer.",
    "dialect": "File-level attribute selecting the Rust dialect mode.",
}

PRIMITIVE_TYPES = {
    "u8": "Unsigned 8-bit integer",
    "u16": "Unsigned 16-bit integer",
    "u32": "Unsigned 32-bit integer",
    "u64": "Unsigned 64-bit integer",
    "u128": "Unsigned 128-bit integer",
    "usize": "Unsigned pointer-sized integer",
    "i8": "Signed 8-bit integer",
    "i16": "Signed 16-bit integer",
    "i32": "Signed 32-bit integer",
    "i64": "Signed 64-bit integer",
    "i128": "Signed 128-bit integer",
    "isize": "Signed pointer-sized integer",
    "f32": "32-bit floating point",
    "f64": "64-bit floating point",
    "bool": "Boolean type (`true`/`false`)",
    "char": "Unicode scalar value",
    "str": "String slice type",
}

_TOKEN_TYPE_INDEX = {
    "keyword": 0,
    "comment": 1,
    "string": 2,
    "number": 3,
    "function": 4,
    "struct": 5,
    "enum": 6,
    "interface": 7,
    "type": 8,
    "variable": 9,
    "parameter": 10,
    "property": 11,
    "macro": 12,
    "namespace": 13,
}

_KIND_TO_TOKEN_TYPE = {
    sym.FUNCTION: "function",
    sym.METHOD: "function",
    sym.STRUCT: "struct",
    sym.ENUM: "enum",
    sym.ENUM_MEMBER: "enum",
    sym.INTERFACE: "interface",
    sym.CLASS: "type",
    sym.MODULE: "namespace",
    sym.CONSTANT: "variable",
    sym.VARIABLE: "variable",
    sym.FIELD: "property",
}

_COMPLETION_KIND = {
    sym.FUNCTION: 3,
    sym.METHOD: 3,
    sym.STRUCT: 22,
    sym.ENUM: 13,
    sym.INTERFACE: 8,
    sym.CLASS: 7,
    sym.MODULE: 9,
    sym.CONSTANT: 21,
    sym.VARIABLE: 6,
    sym.FIELD: 10,
    sym.ENUM_MEMBER: 20,
}

_FOLD_NODE_TYPES = frozenset(
    {
        "function_item",
        "function_signature_item",
        "struct_item",
        "union_item",
        "enum_item",
        "trait_item",
        "impl_item",
        "mod_item",
        "field_declaration_list",
        "ordered_field_declaration_list",
        "declaration_list",
        "enum_variant_list",
        "block",
        "match_block",
        "antt_block",
        "where_clause",
        "parameters",
    }
)

_STRING_NODE_TYPES = frozenset(
    {"string_literal", "raw_string_literal", "char_literal", "byte_literal"}
)
_NUMBER_NODE_TYPES = frozenset({"integer_literal", "float_literal"})
_COMMENT_NODE_TYPES = frozenset({"line_comment", "block_comment", "doc_comment"})


@dataclass
class _Context:
    path: str
    uri: str
    document: Document
    root: Any
    word: Dict[str, Any]
    line: int
    character: int


def _context(server: Any, params: Dict[str, Any]) -> Optional[_Context]:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    if not path:
        return None
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path)
    if pair is None:
        return None
    document, tree = pair
    root = tree.root_node
    position = params.get("position") or {}
    line = int(position.get("line", 0))
    character = int(position.get("character", 0))
    word = document.word_at(line, character)
    if word is None:
        return None
    if not sym.is_code_position(root, word["start_byte"], word["end_byte"]):
        return None
    return _Context(path, uri, document, root, word, line, character)


# ---------------------------------------------------------------------------
# local bindings
# ---------------------------------------------------------------------------
def _pattern_identifiers(node: Any) -> List[Any]:
    out: List[Any] = []

    def visit(n: Any) -> None:
        if n.type in ("identifier", "shorthand_field_identifier"):
            out.append(n)
            return
        for child in n.named_children:
            visit(child)

    visit(node)
    return out


def _local_bindings(
    document: Document, root: Any, position_byte: int
) -> List[Dict[str, Any]]:
    """Parameters and `let` bindings visible at *position_byte*."""
    node = root.descendant_for_byte_range(
        position_byte, min(position_byte + 1, len(document.source_bytes))
    )
    func = None
    current = node
    while current is not None:
        if current.type in ("function_item", "function_signature_item"):
            func = current
            break
        current = current.parent
    if func is None:
        return []
    bindings: List[Dict[str, Any]] = []

    params_node = func.child_by_field_name("parameters")
    if params_node is not None:
        for param in params_node.named_children:
            if param.type == "self_parameter":
                continue
            pattern = param.child_by_field_name("pattern")
            if pattern is None:
                continue
            for ident in _pattern_identifiers(pattern):
                bindings.append(_binding_entry(document, ident, param.start_byte))

    body = func.child_by_field_name("body")
    if body is not None:
        for child in sym.iter_nodes(body):
            if child.type != "let_declaration":
                continue
            pattern = child.child_by_field_name("pattern")
            if pattern is None:
                continue
            for ident in _pattern_identifiers(pattern):
                bindings.append(_binding_entry(document, ident, child.end_byte))
    return bindings


def _binding_entry(document: Document, ident: Any, visible_from: int) -> Dict[str, Any]:
    name = document.source_bytes[ident.start_byte : ident.end_byte].decode("utf-8", "replace")
    line = document.byte_to_position(ident.start_byte)["line"]
    return {
        "name": name,
        "start_byte": ident.start_byte,
        "end_byte": ident.end_byte,
        "range": document.range_from_bytes(ident.start_byte, ident.end_byte),
        "visible_from": visible_from,
        "signature": document.lines[line].strip() if 0 <= line < len(document.lines) else name,
    }


def _resolve_local(ctx: _Context, name: str) -> Optional[Dict[str, Any]]:
    candidates = [
        b
        for b in _local_bindings(ctx.document, ctx.root, ctx.word["start_byte"])
        if b["name"] == name and b["visible_from"] <= ctx.word["start_byte"]
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda b: b["visible_from"])
    return candidates[-1]


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------
def definition(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return None
    name = ctx.word["name"]
    local = _resolve_local(ctx, name)
    if local is not None:
        return [{"uri": ctx.uri, "range": local["range"]}]
    defs = server.index.definitions_for(name, ctx.path)
    if not defs:
        return None
    return [
        {"uri": server.path_to_uri(d.file), "range": d.selection_range}
        for d in defs[:50]
    ]


def references(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return []
    include_declaration = bool(
        (params.get("context") or {}).get("includeDeclaration", True)
    )
    occurrences = server.index.find_occurrences(
        ctx.word["name"], include_declaration=include_declaration
    )
    return [
        {"uri": server.path_to_uri(path), "range": rng}
        for path, rng in occurrences
    ]


def document_highlight(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return []
    name_bytes = ctx.word["name"].encode("utf-8")
    highlights = []
    for node in sym.identifier_nodes(ctx.root, ctx.document.source_bytes, name_bytes):
        highlights.append(
            {
                "range": ctx.document.range_from_bytes(node.start_byte, node.end_byte),
                "kind": 1,  # Text
            }
        )
    return highlights


def hover(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return None
    name = ctx.word["name"]
    local = _resolve_local(ctx, name)
    if local is not None:
        return _hover_result(
            f"```rattle\n{local['signature']}\n```\n\n*local binding* — `{name}`",
            ctx.word["range"],
        )
    defs = server.index.definitions_for(name, ctx.path)
    if defs:
        defn: Definition = defs[0]
        parts = [f"```rattle\n{defn.signature or defn.name}\n```"]
        parts.append(f"*{defn.kind_name}* — `{defn.name}`")
        if defn.doc:
            parts.append(defn.doc)
        return _hover_result("\n\n".join(parts), ctx.word["range"])
    if name in KEYWORDS:
        return _hover_result(
            f"**Rattle keyword** `{name}`\n\n{KEYWORDS[name]}", ctx.word["range"]
        )
    if name in PRIMITIVE_TYPES:
        return _hover_result(
            f"**Primitive type** `{name}`\n\n{PRIMITIVE_TYPES[name]}",
            ctx.word["range"],
        )
    return None


def _hover_result(markdown: str, rng: Dict[str, Any]) -> Dict[str, Any]:
    return {"contents": {"kind": "markdown", "value": markdown}, "range": rng}


def prepare_rename(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return None
    name = ctx.word["name"]
    if name in KEYWORDS or name in PRIMITIVE_TYPES:
        return None
    return {"range": ctx.word["range"], "placeholder": name}


def rename_response(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        raise RpcError(-32602, "rename: no identifier at position")
    old_name = ctx.word["name"]
    new_name = params.get("newName") or ""
    if not isinstance(new_name, str) or not _IDENT_RE.match(new_name):
        raise RpcError(-32602, f"rename: invalid identifier {new_name!r}")
    if new_name in KEYWORDS:
        raise RpcError(-32602, f"rename: {new_name!r} is a keyword")
    if new_name == old_name:
        return {"changes": {}}
    occurrences = server.index.find_occurrences(old_name, include_declaration=True)
    if not occurrences:
        raise RpcError(-32602, f"rename: no occurrences of {old_name!r}")
    changes: Dict[str, List[Dict[str, Any]]] = {}
    for path, rng in occurrences:
        changes.setdefault(server.path_to_uri(path), []).append(
            {"range": rng, "newText": new_name}
        )
    return {"changes": changes}


def completion(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    items: List[Dict[str, Any]] = []
    seen: set = set()

    def add_item(label: str, kind: int, detail: str = "") -> None:
        if not label or label in seen:
            return
        seen.add(label)
        item: Dict[str, Any] = {"label": label, "kind": kind}
        if detail:
            item["detail"] = detail
        items.append(item)

    for word, description in KEYWORDS.items():
        if word.endswith("!"):
            continue
        add_item(word, 14, description.split(";")[0][:60])
    for type_name, description in PRIMITIVE_TYPES.items():
        add_item(type_name, 25, description)

    defs_by_name = getattr(server.index, "defs_by_name", {})
    if pair is not None:
        document, tree = pair
        for node in sym.iter_nodes(tree.root_node):
            if node.type in sym.IDENTIFIER_NODE_TYPES:
                label = document.source_bytes[node.start_byte : node.end_byte].decode(
                    "utf-8", "replace"
                )
                if label in KEYWORDS or label in PRIMITIVE_TYPES:
                    continue
                kind = 6  # Variable
                defs = defs_by_name.get(label)
                if defs:
                    kind = _COMPLETION_KIND.get(defs[0].kind, 6)
                add_item(label, kind)
    server.index.ensure_scanned()
    for name, defs in sorted(getattr(server.index, "defs_by_name", {}).items()):
        if name in seen:
            continue
        add_item(name, _COMPLETION_KIND.get(defs[0].kind, 6) if defs else 6)
        if len(items) >= 400:
            break
    return {"isIncomplete": False, "items": items[:400]}


def folding_range(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return []
    document, tree = pair
    ranges: List[Dict[str, Any]] = []
    seen: set = set()
    for node in sym.iter_nodes(tree.root_node):
        if node.type not in _FOLD_NODE_TYPES:
            continue
        start_line = document.byte_to_position(node.start_byte)["line"]
        end_line = document.byte_to_position(node.end_byte)["line"]
        if end_line <= start_line:
            continue
        key = (start_line, end_line)
        if key in seen:
            continue
        seen.add(key)
        entry: Dict[str, Any] = {"startLine": start_line, "endLine": end_line}
        if node.type == "antt_block" or node.type in _COMMENT_NODE_TYPES:
            entry["kind"] = "antt" if node.type == "antt_block" else "comment"
        ranges.append(entry)
    ranges.sort(key=lambda r: (r["startLine"], r["endLine"]))
    return ranges


def selection_range(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return []
    document, tree = pair
    root = tree.root_node
    results: List[Dict[str, Any]] = []
    for position in params.get("positions") or []:
        line = int(position.get("line", 0))
        character = int(position.get("character", 0))
        byte = document.position_to_byte(line, character)
        node = root.descendant_for_byte_range(
            byte, min(byte + 1, len(document.source_bytes))
        ) or root
        ranges: List[Tuple[Dict[str, Any], Tuple[int, int, int, int]]] = []
        current = node
        last_key = None
        while current is not None:
            rng = document.range_from_bytes(current.start_byte, current.end_byte)
            key = (
                rng["start"]["line"],
                rng["start"]["character"],
                rng["end"]["line"],
                rng["end"]["character"],
            )
            if key != last_key:
                ranges.append((rng, key))
                last_key = key
            current = current.parent
        inner: Optional[Dict[str, Any]] = None
        for rng, _key in reversed(ranges):  # outermost first
            if inner is None:
                inner = {"range": rng}
            else:
                inner = {"range": rng, "parent": inner}
        results.append(inner or {"range": {"start": {"line": line, "character": character}, "end": {"line": line, "character": character}}})
    return results


def semantic_tokens(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return {"data": []}
    document, tree = pair
    root = tree.root_node

    _, flat_defs = sym.extract_definitions(document, root)
    def_by_start = {d.name_start_byte: d for d in flat_defs}
    defs_by_name: Dict[str, List[Definition]] = {}
    for defn in flat_defs:
        defs_by_name.setdefault(defn.name, []).append(defn)

    tokens: List[Tuple[int, int, int, int, int]] = []  # line, col, length, type, mod

    def add_token(start_byte: int, end_byte: int, token_type: str, declaration: bool) -> None:
        text = document.source_bytes[start_byte:end_byte].decode("utf-8", "replace")
        if not text or "\n" in text:
            return
        pos = document.byte_to_position(start_byte)
        length = sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)
        type_index = _TOKEN_TYPE_INDEX.get(token_type)
        if type_index is None:
            return
        tokens.append(
            (pos["line"], pos["character"], length, type_index, 1 if declaration else 0)
        )

    def visit(node: Any) -> None:
        node_type = node.type
        if node_type in _COMMENT_NODE_TYPES:
            add_token(node.start_byte, node.end_byte, "comment", False)
            return
        if node_type in _STRING_NODE_TYPES:
            add_token(node.start_byte, node.end_byte, "string", False)
            return
        if node_type in _NUMBER_NODE_TYPES:
            add_token(node.start_byte, node.end_byte, "number", False)
            return
        if node_type in ("identifier", "type_identifier", "field_identifier", "shorthand_field_identifier"):
            text = document.source_bytes[node.start_byte:node.end_byte].decode(
                "utf-8", "replace"
            )
            declaration = node.start_byte in def_by_start
            token_type = "variable"
            if declaration:
                token_type = _KIND_TO_TOKEN_TYPE.get(def_by_start[node.start_byte].kind, "variable")
            elif node_type == "field_identifier":
                token_type = "property"
            else:
                defs = defs_by_name.get(text)
                if defs:
                    token_type = _KIND_TO_TOKEN_TYPE.get(defs[0].kind, "variable")
                else:
                    ancestor = node.parent
                    depth = 0
                    while ancestor is not None and depth < 3:
                        if ancestor.type in ("parameter", "closure_parameters"):
                            token_type = "parameter"
                            break
                        if ancestor.type == "macro_invocation":
                            token_type = "macro"
                            break
                        ancestor = ancestor.parent
                        depth += 1
            add_token(node.start_byte, node.end_byte, token_type, declaration)
            # children of identifier-like leaves are none; fall through harmless
        elif node_type == "primitive_type":
            add_token(node.start_byte, node.end_byte, "type", False)
        elif not node.children:
            text = document.source_bytes[node.start_byte:node.end_byte].decode(
                "utf-8", "replace"
            )
            if text in KEYWORDS or text in PRIMITIVE_TYPES:
                add_token(node.start_byte, node.end_byte, "keyword", False)
            return
        for child in node.children:
            visit(child)

    visit(root)
    tokens.sort(key=lambda t: (t[0], t[1]))
    data: List[int] = []
    prev_line = 0
    prev_col = 0
    for line, col, length, type_index, mod_bits in tokens:
        delta_line = line - prev_line
        delta_col = col - prev_col if delta_line == 0 else col
        if delta_line == 0 and delta_col < 0:
            continue
        data.extend([delta_line, delta_col, length, type_index, mod_bits])
        prev_line = line
        prev_col = col
    return {"data": data}
