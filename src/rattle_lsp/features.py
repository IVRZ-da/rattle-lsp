"""LSP feature implementations (navigation, hover, rename, completion, tokens)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import scopes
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
    "const": "Constant item or const pointer.",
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
        "match_arm",
        "use_list",
        "clause_list",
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
# local bindings (scope-aware, see rattle_lsp.scopes)
# ---------------------------------------------------------------------------
def _local_target(
    ctx: _Context, bindings: List[scopes.LocalBinding]
) -> Optional[scopes.LocalBinding]:
    """Local binding at the cursor, or None for items, fields and types."""
    start = ctx.word["start_byte"]
    end = ctx.word["end_byte"]
    node = ctx.root.descendant_for_byte_range(start, max(end, start + 1))
    if node is None or node.type not in scopes.IDENTIFIER_TYPES:
        return None
    binding = scopes.binding_for_node(bindings, start, end)
    if binding is not None:
        return binding
    return scopes.resolve_binding(bindings, ctx.word["name"], start)


def _decl_nodes(binding: scopes.LocalBinding) -> List[Any]:
    nodes = binding.nodes or ((binding.node,) if binding.node is not None else ())
    return [n for n in nodes if n is not None]


def _local_locations(ctx: _Context, nodes: List[Any]) -> List[Dict[str, Any]]:
    return [
        {
            "uri": ctx.uri,
            "range": ctx.document.range_from_bytes(n.start_byte, n.end_byte),
        }
        for n in nodes
    ]


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------
def definition(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return None
    name = ctx.word["name"]
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    if local is not None:
        return _local_locations(ctx, _decl_nodes(local))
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
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    if local is not None:
        decl_ranges = {
            (n.start_byte, n.end_byte) for n in _decl_nodes(local)
        }
        nodes = scopes.binding_occurrences(
            ctx.root, ctx.document.source_bytes, bindings, local
        )
        if not include_declaration:
            nodes = [
                n for n in nodes if (n.start_byte, n.end_byte) not in decl_ranges
            ]
        return _local_locations(ctx, nodes)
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
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    if local is not None:
        nodes = scopes.binding_occurrences(
            ctx.root, ctx.document.source_bytes, bindings, local
        )
    else:
        name_bytes = ctx.word["name"].encode("utf-8")
        nodes = list(
            sym.identifier_nodes(ctx.root, ctx.document.source_bytes, name_bytes)
        )
    highlights = [
        {
            "range": ctx.document.range_from_bytes(node.start_byte, node.end_byte),
            "kind": 1,  # Text
        }
        for node in nodes
    ]
    return highlights


def hover(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return None
    name = ctx.word["name"]
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    if local is not None:
        line = ctx.document.byte_to_position(local.decl_start)["line"]
        signature = (
            ctx.document.lines[line].strip()
            if 0 <= line < len(ctx.document.lines)
            else name
        )
        return _hover_result(
            f"```rattle\n{signature}\n```\n\n*local binding* — `{name}`",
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
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    if local is not None:
        nodes = scopes.binding_occurrences(
            ctx.root, ctx.document.source_bytes, bindings, local
        )
        seen_ranges: set = set()
        edits: List[Dict[str, Any]] = []
        for node in nodes:
            key = (node.start_byte, node.end_byte)
            if key in seen_ranges:
                continue
            seen_ranges.add(key)
            edits.append(
                {
                    "range": ctx.document.range_from_bytes(
                        node.start_byte, node.end_byte
                    ),
                    "newText": new_name,
                }
            )
        return {"changes": {ctx.uri: edits}}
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
    request = params.get("textDocument") or {}
    uri = request.get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    position = params.get("position") or {}
    line = int(position.get("line", 0) or 0)
    character = int(position.get("character", 0) or 0)

    # Prefix and context in front of the cursor (UTF-16 position -> bytes).
    prefix = ""
    stripped = ""
    if pair is not None:
        document, _tree = pair
        line_start = document.line_byte_start(line)
        cursor_byte = document.position_to_byte(line, character)
        before = document.source_bytes[line_start:cursor_byte].decode(
            "utf-8", "replace"
        )
        match = re.search(r"[A-Za-z0-9_]*$", before)
        prefix = match.group(0) if match else ""
        stripped = before[: len(before) - len(prefix)].rstrip()

    member_context = stripped.endswith(".") or stripped.endswith("::")
    lowered = prefix.lower()

    def matches(label: str) -> bool:
        return label.lower().startswith(lowered)

    raw: List[Tuple[int, int, Dict[str, Any]]] = []
    seen: set = set()

    def add_item(
        label: str, kind: int, detail: str = "", priority: int = 2
    ) -> None:
        if not label or label in seen or not matches(label):
            return
        seen.add(label)
        item: Dict[str, Any] = {"label": label, "kind": kind}
        if detail:
            item["detail"] = detail
        raw.append((priority, kind, item))

    if not member_context:
        for word, description in KEYWORDS.items():
            if word.endswith("!"):
                continue
            add_item(word, 14, description.split(";")[0][:60], priority=3)
        for type_name, description in PRIMITIVE_TYPES.items():
            add_item(type_name, 25, description, priority=2)

    defs_by_name = getattr(server.index, "defs_by_name", {})
    if not member_context and pair is not None:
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
                add_item(label, kind, priority=1)
    server.index.ensure_scanned()
    for name in sorted(defs_by_name):
        defs = defs_by_name[name]
        kind = _COMPLETION_KIND.get(defs[0].kind, 6) if defs else 6
        add_item(name, kind, priority=1 if member_context else 2)

    raw.sort(key=lambda entry: (entry[0], entry[2]["label"].lower(), entry[1]))
    items = [entry[2] for entry in raw]
    truncated = len(items) > 400
    return {"isIncomplete": truncated, "items": items[:400]}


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


_SEMANTIC_CACHE_ATTR = "_rattle_semantic_tokens"


def _semantic_tokens_for(
    document: Document, root: Any
) -> List[Tuple[int, int, int, int, int]]:
    """Cached (line, col, length, type_index, modifiers) tokens for *root*."""
    cached = getattr(document, _SEMANTIC_CACHE_ATTR, None)
    if cached is not None and cached[0] == root:
        return cached[1]

    _, flat_defs = sym.extract_definitions(document, root)
    def_by_start = {d.name_start_byte: d for d in flat_defs}
    defs_by_name: Dict[str, List[Definition]] = {}
    for defn in flat_defs:
        defs_by_name.setdefault(defn.name, []).append(defn)
    local_bindings = scopes.collect_local_bindings(root, document.source_bytes)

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

    def local_kind(binding: Any) -> str:
        return (
            "parameter"
            if binding.kind in ("param", "closure_param")
            else "variable"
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
        if node_type in (
            "identifier",
            "type_identifier",
            "field_identifier",
            "shorthand_field_identifier",
        ):
            text = document.source_bytes[node.start_byte : node.end_byte].decode(
                "utf-8", "replace"
            )
            item_decl = def_by_start.get(node.start_byte)
            local_decl = (
                scopes.binding_for_node(
                    local_bindings, node.start_byte, node.end_byte
                )
                if node_type in scopes.IDENTIFIER_TYPES
                else None
            )
            declaration = item_decl is not None or local_decl is not None
            token_type: Optional[str] = None
            if item_decl is not None:
                token_type = _KIND_TO_TOKEN_TYPE.get(item_decl.kind, "variable")
            if local_decl is not None:
                token_type = local_kind(local_decl)
            if token_type is None:
                if node_type == "field_identifier":
                    token_type = "property"
                elif node_type == "type_identifier":
                    token_type = "type"
                else:
                    resolved = scopes.resolve_binding(
                        local_bindings, text, node.start_byte
                    )
                    if resolved is not None:
                        token_type = local_kind(resolved)
                    else:
                        defs = defs_by_name.get(text)
                        if defs:
                            token_type = _KIND_TO_TOKEN_TYPE.get(
                                defs[0].kind, "variable"
                            )
                        else:
                            token_type = "variable"
                            ancestor = node.parent
                            depth = 0
                            while ancestor is not None and depth < 3:
                                if ancestor.type in (
                                    "parameter",
                                    "closure_parameters",
                                ):
                                    token_type = "parameter"
                                    break
                                if ancestor.type == "macro_invocation":
                                    token_type = "macro"
                                    break
                                ancestor = ancestor.parent
                                depth += 1
            add_token(node.start_byte, node.end_byte, token_type, declaration)
        elif node_type == "primitive_type":
            add_token(node.start_byte, node.end_byte, "type", False)
        elif not node.children:
            text = document.source_bytes[node.start_byte : node.end_byte].decode(
                "utf-8", "replace"
            )
            if text in KEYWORDS or text in PRIMITIVE_TYPES:
                add_token(node.start_byte, node.end_byte, "keyword", False)
            return
        for child in node.children:
            visit(child)

    visit(root)
    tokens.sort(key=lambda t: (t[0], t[1]))
    setattr(document, _SEMANTIC_CACHE_ATTR, (root, tokens))
    return tokens


def _encode_semantic_tokens(tokens: List[Tuple[int, int, int, int, int]]) -> List[int]:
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
    return data


def _semantic_context(server: Any, params: Dict[str, Any]) -> Tuple[str, Any]:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    return path, pair


def _store_result(server: Any, path: str, data: List[int]) -> str:
    seq = getattr(server, "_semantic_seq", 0) + 1
    server._semantic_seq = seq
    result_id = f"rattle-sem-{seq}"
    results = getattr(server, "_semantic_results", None)
    if results is None:
        results = {}
        server._semantic_results = results
    results[result_id] = (path, list(data))
    while len(results) > 32:
        results.pop(next(iter(results)))
    return result_id


def semantic_tokens(server: Any, params: Dict[str, Any]) -> Any:
    path, pair = _semantic_context(server, params)
    if pair is None:
        return {"data": []}
    document, tree = pair
    tokens = _semantic_tokens_for(document, tree.root_node)
    data = _encode_semantic_tokens(tokens)
    result: Dict[str, Any] = {"data": data}
    if hasattr(server, "_semantic_seq"):
        result["resultId"] = _store_result(server, path, data)
    return result


def semantic_tokens_range(server: Any, params: Dict[str, Any]) -> Any:
    path, pair = _semantic_context(server, params)
    if pair is None:
        return {"data": []}
    document, tree = pair
    tokens = _semantic_tokens_for(document, tree.root_node)
    rng = params.get("range") or {}
    start = rng.get("start") or {}
    end = rng.get("end") or {}
    start_line = int(start.get("line", 0) or 0)
    start_char = int(start.get("character", 0) or 0)
    end_line = int(end.get("line", start_line) or 0)
    end_char = int(end.get("character", 0) or 0)
    filtered = [
        token
        for token in tokens
        if (
            (token[0] > start_line or (token[0] == start_line and token[1] >= start_char))
            and (token[0] < end_line or (token[0] == end_line and token[1] < end_char))
        )
    ]
    return {"data": _encode_semantic_tokens(filtered)}


def semantic_tokens_delta(server: Any, params: Dict[str, Any]) -> Any:
    path, pair = _semantic_context(server, params)
    previous_id = params.get("previousResultId") or ""
    if pair is None:
        result_id = _store_result(server, path, [])
        return {"resultId": result_id, "edits": []}
    document, tree = pair
    tokens = _semantic_tokens_for(document, tree.root_node)
    current = _encode_semantic_tokens(tokens)
    stored = getattr(server, "_semantic_results", {}).get(previous_id)
    if stored is not None and stored[0] == path:
        if stored[1] == current:
            return {"resultId": previous_id, "edits": []}
        result_id = _store_result(server, path, current)
        return {
            "resultId": result_id,
            "edits": [
                {"start": 0, "deleteCount": len(stored[1]), "data": current}
            ],
        }
    result_id = _store_result(server, path, current)
    return {"resultId": result_id, "data": current}


# ---------------------------------------------------------------------------
# signature help (rs8)
# ---------------------------------------------------------------------------
def _call_callee_name(node: Any, source: bytes) -> str:
    if node is None:
        return ""
    node_type = node.type
    if node_type == "identifier":
        return node.text.decode("utf-8", "replace") if node.text is not None else ""
    if node_type == "field_expression":
        field = node.child_by_field_name("field")
        return field.text.decode("utf-8", "replace") if field is not None and field.text else ""
    if node_type == "scoped_identifier":
        name = node.child_by_field_name("name")
        if name is not None and name.text is not None:
            return name.text.decode("utf-8", "replace")
        return ""
    if node_type == "generic_function":
        return _call_callee_name(node.child_by_field_name("function"), source)
    return ""


def _find_parameter_list(
    server: Any, definition: Definition, fallback: Any
) -> List[str]:
    pair = (
        server.index.document_and_tree(definition.file)
        if definition.file
        else fallback
    )
    if pair is None:
        return []
    _document, tree = pair
    node = tree.root_node.descendant_for_byte_range(
        definition.start_byte, max(definition.name_end_byte, definition.start_byte + 1)
    )
    while node is not None and node.type not in (
        "function_item",
        "function_signature_item",
    ):
        node = node.parent
    if node is None:
        return []
    params = node.child_by_field_name("parameters")
    if params is None:
        return []
    result: List[str] = []
    for child in params.named_children:
        text = " ".join(child.text.decode("utf-8", "replace").split()) if child.text is not None else ""
        if text:
            result.append(text)
    return result


def _signature_contract_clauses(server: Any, definition: Definition) -> str:
    if not definition.file:
        return ""
    pair = server.index.document_and_tree(definition.file)
    if pair is None:
        return ""
    document, tree = pair
    node = tree.root_node.descendant_for_byte_range(
        definition.start_byte, max(definition.name_end_byte, definition.start_byte + 1)
    )
    while node is not None and node.type not in (
        "function_item",
        "function_signature_item",
    ):
        node = node.parent
    if node is None:
        return ""
    clauses: List[str] = []
    for child in node.children:
        if child.type == "clause_list":
            raw = document.source_bytes[child.start_byte : child.end_byte].decode(
                "utf-8", "replace"
            )
            clauses.append(" ".join(raw.split()))
    return "\n".join(clauses)


def _active_parameter(args_text: str) -> int:
    depth = 0
    count = 0
    in_string: Optional[str] = None
    escaped = False
    for ch in args_text:
        if in_string is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_string:
                in_string = None
            continue
        if ch in ('"', "'"):
            in_string = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            count += 1
    return count


def signature_help(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return None
    document, tree = pair
    position = params.get("position") or {}
    byte = document.position_to_byte(
        int(position.get("line", 0) or 0),
        int(position.get("character", 0) or 0),
    )
    root = tree.root_node
    node = root.descendant_for_byte_range(byte, min(byte + 1, len(document.source_bytes)))
    call = None
    args = None
    while node is not None:
        if node.type == "call_expression":
            candidate = node.child_by_field_name("arguments")
            if candidate is not None and candidate.start_byte <= byte <= candidate.end_byte:
                call = node
                args = candidate
                break
        node = node.parent
    if call is None or args is None:
        return None
    callee = call.child_by_field_name("function")
    name = _call_callee_name(callee, document.source_bytes)
    if not name:
        return None
    definitions = [
        d
        for d in server.index.definitions_for(name, path)
        if d.kind in (sym.FUNCTION, sym.METHOD)
    ]
    if not definitions:
        return None

    signatures: List[Dict[str, Any]] = []
    for definition in definitions[:3]:
        params_list = _find_parameter_list(server, definition, pair)
        clauses = _signature_contract_clauses(server, definition)
        label = " ".join(definition.signature.split()) or definition.name
        doc_parts: List[str] = []
        if definition.doc:
            doc_parts.append(definition.doc)
        if clauses:
            doc_parts.append(f"```rattle\n{clauses}\n```")
        signature: Dict[str, Any] = {
            "label": label,
            "parameters": [{"label": p} for p in params_list],
        }
        if doc_parts:
            signature["documentation"] = {
                "kind": "markdown",
                "value": "\n\n".join(doc_parts),
            }
        signatures.append(signature)

    args_prefix = document.source_bytes[
        args.start_byte + 1 : max(args.start_byte + 1, byte)
    ].decode("utf-8", "replace")
    active = _active_parameter(args_prefix)
    param_count = len(signatures[0]["parameters"])
    if param_count > 0:
        active = max(0, min(active, param_count - 1))
    return {
        "signatures": signatures,
        "activeSignature": 0,
        "activeParameter": active,
    }


# ---------------------------------------------------------------------------
# code actions (rs9)
# ---------------------------------------------------------------------------
_ACTION_ITEM_TYPES = frozenset(
    {
        "function_item",
        "function_signature_item",
        "struct_item",
        "union_item",
        "enum_item",
        "trait_item",
        "impl_item",
        "mod_item",
        "type_item",
        "const_item",
        "static_item",
        "macro_definition",
    }
)


def _insert_edit(position: Dict[str, int], text: str) -> Dict[str, Any]:
    return {"range": {"start": position, "end": dict(position)}, "newText": text}


def code_action(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return []
    document, tree = pair
    rng = params.get("range") or {}
    start = rng.get("start") or {}
    line = int(start.get("line", 0) or 0)
    character = int(start.get("character", 0) or 0)
    byte = document.position_to_byte(line, character)
    root = tree.root_node
    node = root.descendant_for_byte_range(byte, min(byte + 1, len(document.source_bytes)))

    actions: List[Dict[str, Any]] = []

    # 1. function-level refactors while the cursor is inside a function item
    func = node
    while func is not None and func.type not in (
        "function_item",
        "function_signature_item",
    ):
        func = func.parent
    if func is not None:
        body = func.child_by_field_name("body")
        clause_texts = [
            document.source_bytes[child.start_byte : child.end_byte].decode(
                "utf-8", "replace"
            )
            for child in func.children
            if child.type == "clause_list"
        ]
        joined_clauses = " ".join(clause_texts)
        insert_at = (
            body.start_byte if body is not None else func.end_byte
        )
        insert_pos = document.byte_to_position(insert_at)
        if "requires" not in joined_clauses:
            actions.append(
                {
                    "title": "Add requires clause",
                    "kind": "refactor.rewrite",
                    "edit": {
                        "changes": {
                            uri: [
                                _insert_edit(
                                    insert_pos,
                                    " requires { true }\n",
                                )
                            ]
                        }
                    },
                }
            )
        if "ensures" not in joined_clauses:
            actions.append(
                {
                    "title": "Add ensures clause",
                    "kind": "refactor.rewrite",
                    "edit": {
                        "changes": {
                            uri: [
                                _insert_edit(
                                    insert_pos,
                                    " ensures { true }\n",
                                )
                            ]
                        }
                    },
                }
            )
        if body is not None and body.start_byte <= byte <= body.end_byte:
            block_pos = document.byte_to_position(body.start_byte + 1)
            actions.append(
                {
                    "title": "Add prove! block",
                    "kind": "refactor.rewrite",
                    "edit": {
                        "changes": {
                            uri: [
                                _insert_edit(
                                    block_pos,
                                    "\n    prove! { }\n",
                                )
                            ]
                        }
                    },
                }
            )

    # 2. insert doc comment on the enclosing item when none exists yet
    item = node
    while item is not None and item.type not in _ACTION_ITEM_TYPES:
        item = item.parent
    if item is not None:
        previous = item.prev_named_sibling
        has_doc = False
        while previous is not None and previous.type in _COMMENT_NODE_TYPES:
            text = document.source_bytes[previous.start_byte : previous.end_byte]
            if text.startswith(b"///") or text.startswith(b"/**"):
                has_doc = True
                break
            previous = previous.prev_named_sibling
        if not has_doc:
            item_line = document.byte_to_position(item.start_byte)["line"]
            line_start = document.line_byte_start(item_line)
            item_pos = document.byte_to_position(item.start_byte)
            indent = (
                document.source_bytes[line_start : item.start_byte]
                .decode("utf-8", "replace")
            )
            if indent.strip() == "":
                actions.append(
                    {
                        "title": "Insert doc comment",
                        "kind": "refactor.rewrite",
                        "edit": {
                            "changes": {
                                uri: [
                                    {
                                        "range": {
                                            "start": {"line": item_line, "character": 0},
                                            "end": {"line": item_line, "character": 0},
                                        },
                                        "newText": f"{indent}/// \n",
                                    }
                                ]
                            }
                        },
                    }
                )

    # 3. import quickfix for an unresolved identifier under the cursor
    word = document.word_at(line, character)
    if word is not None and node is not None and node.type in scopes.IDENTIFIER_TYPES:
        name = word["name"]
        is_keyword = name in KEYWORDS or name in PRIMITIVE_TYPES
        is_item = bool(server.index.definitions_for(name, path))
        bindings = scopes.collect_local_bindings(root, document.source_bytes)
        is_local = scopes.resolve_binding(bindings, name, word["start_byte"]) is not None
        if not is_keyword and not is_item and not is_local:
            actions.append(
                {
                    "title": f"Add use for `{name}`",
                    "kind": "quickfix",
                    "edit": {
                        "changes": {
                            uri: [
                                {
                                    "range": {
                                        "start": {"line": 0, "character": 0},
                                        "end": {"line": 0, "character": 0},
                                    },
                                    "newText": f"use crate::{name};\n",
                                }
                            ]
                        }
                    },
                }
            )
    return actions


# ---------------------------------------------------------------------------
# inlay hints, implementation, typeDefinition, documentLink (rs10)
# ---------------------------------------------------------------------------
def _param_name(text: str) -> Optional[str]:
    cleaned = text.strip()
    cleaned = re.sub(r"^(?:mut|ref|ghost|const|pin)\s+", "", cleaned)
    cleaned = re.sub(r"^[&*]+\s*", "", cleaned)
    match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", cleaned)
    if not match:
        return None
    name = match.group(1)
    if name in ("self", "_"):
        return None
    return name


def inlay_hint(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None:
        return []
    document, tree = pair
    rng = params.get("range") or {}
    if rng:
        start_pos = rng.get("start") or {}
        end_pos = rng.get("end") or {}
        start_key = (
            int(start_pos.get("line", 0) or 0),
            int(start_pos.get("character", 0) or 0),
        )
        end_key = (
            int(end_pos.get("line", 10**9) or 0),
            int(end_pos.get("character", 10**9) or 0),
        )
    else:
        start_key = (0, 0)
        end_key = (10**9, 10**9)

    hints: List[Dict[str, Any]] = []
    for node in sym.iter_nodes(tree.root_node):
        if node.type != "call_expression":
            continue
        args = node.child_by_field_name("arguments")
        func = node.child_by_field_name("function")
        if args is None or func is None:
            continue
        arg_nodes = [
            c for c in args.named_children if c.type not in _COMMENT_NODE_TYPES
        ]
        if not arg_nodes:
            continue
        name = _call_callee_name(func, document.source_bytes)
        if not name:
            continue
        definitions = [
            d
            for d in server.index.definitions_for(name, path)
            if d.kind in (sym.FUNCTION, sym.METHOD)
        ]
        if not definitions:
            continue
        params_list = _find_parameter_list(server, definitions[0], pair)
        if not params_list:
            continue
        offset = 1 if re.match(r"^self\b", params_list[0].strip()) else 0
        for index, arg in enumerate(arg_nodes):
            param_index = index + offset
            if param_index >= len(params_list):
                break
            pname = _param_name(params_list[param_index])
            if not pname:
                continue
            if (
                arg.type == "identifier"
                and document.source_bytes[arg.start_byte : arg.end_byte].decode(
                    "utf-8", "replace"
                )
                == pname
            ):
                continue
            hint_pos = document.byte_to_position(arg.start_byte)
            key = (hint_pos["line"], hint_pos["character"])
            if not (start_key <= key <= end_key):
                continue
            hints.append(
                {
                    "position": hint_pos,
                    "label": f"{pname}: ",
                    "kind": 2,  # Parameter
                }
            )
    hints.sort(key=lambda h: (h["position"]["line"], h["position"]["character"]))
    return hints


def implementation(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return []
    name = ctx.word["name"]
    results: List[Dict[str, Any]] = []
    for file_path in server.index.all_known_paths():
        pair = server.index.document_and_tree(file_path)
        if pair is None:
            continue
        document, tree = pair
        for node in sym.iter_nodes(tree.root_node):
            if node.type != "impl_item":
                continue
            trait = node.child_by_field_name("trait")
            if trait is None:
                continue
            raw = document.source_bytes[trait.start_byte : trait.end_byte].decode(
                "utf-8", "replace"
            )
            if raw.split("::")[-1].strip() == name:
                results.append(
                    {
                        "uri": server.path_to_uri(file_path),
                        "range": document.range_from_bytes(
                            trait.start_byte, trait.end_byte
                        ),
                    }
                )
    return results


def type_definition(server: Any, params: Dict[str, Any]) -> Any:
    ctx = _context(server, params)
    if ctx is None:
        return []
    bindings = scopes.collect_local_bindings(ctx.root, ctx.document.source_bytes)
    local = _local_target(ctx, bindings)
    type_name: Optional[str] = None
    if local is not None:
        for node in _decl_nodes(local):
            current = node.parent
            while current is not None and current.type not in (
                "parameter",
                "let_declaration",
                "const_item",
                "static_item",
                "field_declaration",
            ):
                current = current.parent
            if current is not None:
                type_node = current.child_by_field_name("type")
                if type_node is not None:
                    raw = ctx.document.source_bytes[
                        type_node.start_byte : type_node.end_byte
                    ].decode("utf-8", "replace")
                    match = re.search(r"[A-Za-z_][A-Za-z0-9_]*", raw)
                    if match:
                        type_name = match.group(0)
            break
    else:
        type_name = ctx.word["name"]
    if not type_name:
        return []
    defs = [
        d
        for d in server.index.definitions_for(type_name, ctx.path)
        if d.kind in (sym.STRUCT, sym.ENUM, sym.INTERFACE)
        or d.kind_name == "type"
    ]
    return [
        {"uri": server.path_to_uri(d.file), "range": d.selection_range} for d in defs
    ]


def document_link(server: Any, params: Dict[str, Any]) -> Any:
    uri = (params.get("textDocument") or {}).get("uri") or ""
    path = server.uri_to_path(uri)
    server._ensure_document(uri)
    pair = server.index.document_and_tree(path) if path else None
    if pair is None or not path:
        return []
    document, tree = pair
    base = Path(path).parent
    links: List[Dict[str, Any]] = []
    for node in sym.iter_nodes(tree.root_node):
        if node.type == "mod_item":
            if any(c.type == "declaration_list" for c in node.named_children):
                continue  # inline module has no file target
            name_node = node.child_by_field_name("name")
            if name_node is None:
                name_node = next(
                    (c for c in node.named_children if c.type == "identifier"), None
                )
            if name_node is None:
                continue
            name = document.source_bytes[
                name_node.start_byte : name_node.end_byte
            ].decode("utf-8", "replace")
            target = base / f"{name}.rt"
            if target.is_file():
                links.append(
                    {
                        "range": document.range_from_bytes(
                            name_node.start_byte, name_node.end_byte
                        ),
                        "target": server.path_to_uri(str(target)),
                    }
                )
        elif node.type == "use_declaration":
            raw = document.source_bytes[node.start_byte : node.end_byte].decode(
                "utf-8", "replace"
            )
            match = re.search(
                r"use\s+(?:(?:crate|self|super|::)\s*)*([A-Za-z_][A-Za-z0-9_]*)",
                raw,
            )
            if not match:
                continue
            segment = match.group(1)
            target = base / f"{segment}.rt"
            if target.is_file():
                start_byte = node.start_byte + match.start(1)
                end_byte = node.start_byte + match.end(1)
                links.append(
                    {
                        "range": document.range_from_bytes(start_byte, end_byte),
                        "target": server.path_to_uri(str(target)),
                    }
                )
    links.sort(
        key=lambda entry: (
            entry["range"]["start"]["line"],
            entry["range"]["start"]["character"],
        )
    )
    return links
