"""Scope-aware resolution of local bindings for Rattle syntax trees.

Local bindings are parameters and pattern bindings introduced by ``let``,
``for``, ``if let``, ``while let``, ``match`` arms and closures.  Each
binding carries the byte range in which it is visible; looking up a name
at a position picks the innermost (and latest declared) visible binding,
which also gives exact rename/reference sets for shadowed names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

IDENTIFIER_TYPES = frozenset({"identifier", "shorthand_field_identifier"})

_BLOCK_SCOPE_TYPES = frozenset(
    {"block", "match_block", "declaration_list", "const_block", "unsafe_block"}
)
_FUNCTION_TYPES = frozenset({"function_item", "function_signature_item"})


@dataclass(frozen=True)
class LocalBinding:
    """One local binding and the byte range in which it is visible."""

    name: str
    kind: str
    decl_start: int
    decl_end: int
    scope_start: int
    scope_end: int
    node: Any = field(compare=False, repr=False, default=None)
    nodes: Tuple[Any, ...] = field(compare=False, repr=False, default=())

    @property
    def scope_span(self) -> int:
        return self.scope_end - self.scope_start


def _text(source: bytes, node: Any) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _field_child(node: Any, name: str) -> Optional[Any]:
    child = node.child_by_field_name(name)
    return child


def _named_children_except_type(node: Any) -> Iterable[Any]:
    type_child = node.child_by_field_name("type")
    for child in node.named_children:
        if type_child is not None and child.start_byte == type_child.start_byte and child.end_byte == type_child.end_byte:
            continue
        yield child


def _pattern_bindings(pattern: Any, *, match_pattern: bool = False) -> List[Any]:
    """Identifier nodes that bind a name inside a pattern.

    Field names (``px`` in ``Point { px: x }``), path segments (``Some``,
    ``Point``) and ``type_identifier`` nodes are not bindings.  A bare
    identifier in a match pattern that starts uppercase is treated as a
    unit variant / constant path (``None``), not as a new binding.
    """
    out: List[Any] = []

    def visit(node: Any, in_match: bool) -> None:
        node_type = node.type
        if node_type in IDENTIFIER_TYPES:
            name = node.text.decode("utf-8", "replace") if node.text is not None else ""
            if name == "_":
                return
            if in_match and name[:1].isupper():
                return
            out.append(node)
            return
        if node_type == "field_pattern":
            name_node = node.child_by_field_name("name")
            if name_node is not None and name_node.type == "shorthand_field_identifier":
                out.append(name_node)
            nested = node.child_by_field_name("pattern")
            if nested is not None:
                visit(nested, in_match)
            return
        if node_type in ("struct_pattern", "tuple_struct_pattern", "generic_pattern"):
            for child in _named_children_except_type(node):
                visit(child, in_match)
            return
        if node_type in ("scoped_identifier", "scoped_type_identifier"):
            return
        if node_type in ("type_identifier", "field_identifier", "mutable_specifier"):
            return
        if node_type == "or_pattern":
            for child in node.named_children:
                visit(child, in_match)
            return
        if node_type == "match_pattern":
            for child in node.named_children:
                visit(child, True)
            return
        for child in node.named_children:
            visit(child, in_match)

    visit(pattern, match_pattern)
    # Dedupe nodes in source order (or_patterns can repeat names).
    seen: set = set()
    unique: List[Any] = []
    for node in sorted(out, key=lambda n: (n.start_byte, n.end_byte)):
        key = (node.start_byte, node.end_byte)
        if key in seen:
            continue
        seen.add(key)
        unique.append(node)
    return unique


def _add_bindings(
    bindings: List[LocalBinding],
    source: bytes,
    pattern: Any,
    *,
    kind: str,
    scope_start: int,
    scope_end: int,
    match_pattern: bool = False,
) -> None:
    if pattern is None or scope_end <= scope_start:
        return
    grouped: Dict[str, List[Any]] = {}
    for node in _pattern_bindings(pattern, match_pattern=match_pattern):
        grouped.setdefault(_text(source, node), []).append(node)
    for name, nodes in grouped.items():
        first = nodes[0]
        bindings.append(
            LocalBinding(
                name=name,
                kind=kind,
                decl_start=first.start_byte,
                decl_end=first.end_byte,
                scope_start=scope_start,
                scope_end=scope_end,
                node=first,
                nodes=tuple(nodes),
            )
        )


def _collect_let_conditions(condition: Any) -> List[Tuple[Any, int]]:
    """All ``let_condition``/``let_expression`` (pattern, end_byte) pairs in a condition.

    tree-sitter-rattle >= 0.1.7 has a single let form: ``let PAT = EXPR`` is a
    ``let_expression`` node (Rattle's own parser; also inside ``&&`` chains).
    Older grammars used ``let_condition``/``let_chain``.
    """
    found: List[Tuple[Any, int]] = []
    if condition is None:
        return found
    stack = [condition]
    while stack:
        node = stack.pop()
        if node.type in ("let_condition", "let_expression"):
            pattern = node.child_by_field_name("pattern")
            if pattern is not None:
                found.append((pattern, node.end_byte))
            continue
        for child in node.named_children:
            stack.append(child)
    return found


def collect_local_bindings(root: Any, source: bytes) -> List[LocalBinding]:
    """Collect every local binding in *root* with its visibility range."""
    bindings: List[LocalBinding] = []

    def visit(node: Any, enclosing_blocks: List[Any]) -> None:
        node_type = node.type

        if node_type in _FUNCTION_TYPES:
            params = node.child_by_field_name("parameters")
            body = node.child_by_field_name("body")
            scope_start = params.end_byte if params is not None else node.start_byte
            scope_end = body.end_byte if body is not None else node.end_byte
            if params is not None:
                for param in params.named_children:
                    if param.type == "self_parameter":
                        continue
                    pattern = param.child_by_field_name("pattern")
                    if pattern is None and param.type not in ("parameter", "variadic_parameter"):
                        pattern = param
                    if pattern is not None and param.type != "variadic_parameter":
                        _add_bindings(
                            bindings,
                            source,
                            pattern,
                            kind="param",
                            scope_start=scope_start,
                            scope_end=scope_end,
                        )
            if body is not None:
                visit(body, enclosing_blocks)
            return

        if node_type == "closure_expression":
            params = node.child_by_field_name("parameters")
            body = node.child_by_field_name("body")
            scope_start = params.end_byte if params is not None else node.start_byte
            scope_end = body.end_byte if body is not None else node.end_byte
            if params is not None:
                for param in params.named_children:
                    pattern = param.child_by_field_name("pattern")
                    if pattern is None:
                        pattern = param
                    _add_bindings(
                        bindings,
                        source,
                        pattern,
                        kind="closure_param",
                        scope_start=scope_start,
                        scope_end=scope_end,
                    )
            if body is not None:
                visit(body, enclosing_blocks)
            return

        if node_type == "let_declaration":
            pattern = node.child_by_field_name("pattern")
            # A let binding becomes visible after its declaration statement
            # (not inside its own initializer).
            block = enclosing_blocks[-1] if enclosing_blocks else None
            scope_start = node.end_byte
            scope_end = block.end_byte if block is not None else node.end_byte
            _add_bindings(
                bindings,
                source,
                pattern,
                kind="let",
                scope_start=scope_start,
                scope_end=scope_end,
            )
            for child in node.named_children:
                visit(child, enclosing_blocks)
            return

        if node_type == "for_expression":
            pattern = node.child_by_field_name("pattern")
            body = node.child_by_field_name("body")
            if body is not None:
                _add_bindings(
                    bindings,
                    source,
                    pattern,
                    kind="for",
                    scope_start=body.start_byte,
                    scope_end=body.end_byte,
                )
            for child in node.named_children:
                visit(child, enclosing_blocks)
            return

        if node_type in ("if_expression", "while_expression"):
            condition = node.child_by_field_name("condition")
            body = (
                node.child_by_field_name("consequence")
                if node_type == "if_expression"
                else node.child_by_field_name("body")
            )
            if body is not None:
                for pattern, cond_end in _collect_let_conditions(condition):
                    # Visible in the rest of the condition chain (`&& ...`)
                    # and in the consequence/loop body, not in the else branch.
                    _add_bindings(
                        bindings,
                        source,
                        pattern,
                        kind="if_let" if node_type == "if_expression" else "while_let",
                        scope_start=cond_end,
                        scope_end=body.end_byte,
                    )
            for child in node.named_children:
                visit(child, enclosing_blocks)
            return

        if node_type == "match_arm":
            pattern = node.child_by_field_name("pattern")
            value = node.child_by_field_name("value")
            if value is not None:
                _add_bindings(
                    bindings,
                    source,
                    pattern,
                    kind="match",
                    scope_start=pattern.end_byte if pattern is not None else value.start_byte,
                    scope_end=value.end_byte,
                    match_pattern=True,
                )
            for child in node.named_children:
                visit(child, enclosing_blocks)
            return

        next_blocks = enclosing_blocks
        if node_type in _BLOCK_SCOPE_TYPES:
            next_blocks = enclosing_blocks + [node]
        for child in node.named_children:
            visit(child, next_blocks)

    visit(root, [])
    # Merge bindings that share name, kind and scope (or-patterns such as
    # `A(x) | B(x)` produce one logical binding with several declaration nodes).
    merged: Dict[Tuple[str, str, int, int], LocalBinding] = {}
    for b in bindings:
        key = (b.name, b.kind, b.scope_start, b.scope_end)
        existing = merged.get(key)
        if existing is None:
            merged[key] = b
        else:
            all_nodes = tuple(
                sorted(existing.nodes + b.nodes, key=lambda n: (n.start_byte, n.end_byte))
            )
            first = all_nodes[0]
            merged[key] = LocalBinding(
                name=existing.name,
                kind=existing.kind,
                decl_start=first.start_byte,
                decl_end=first.end_byte,
                scope_start=existing.scope_start,
                scope_end=existing.scope_end,
                node=first,
                nodes=all_nodes,
            )
    result = sorted(
        merged.values(), key=lambda b: (b.decl_start, b.decl_end, b.scope_span)
    )
    return result


def visible_bindings(bindings: List[LocalBinding], position_byte: int) -> List[LocalBinding]:
    """All bindings whose visibility range covers *position_byte*."""
    return [
        b
        for b in bindings
        if b.scope_start <= position_byte < b.scope_end
    ]


def resolve_binding(
    bindings: List[LocalBinding], name: str, position_byte: int
) -> Optional[LocalBinding]:
    """Innermost visible binding called *name* at *position_byte*."""
    candidates = [
        b for b in visible_bindings(bindings, position_byte) if b.name == name
    ]
    if not candidates:
        return None
    # Innermost scope wins (smallest visible span); inside the same span the
    # most recently declared binding shadows earlier ones.
    return min(candidates, key=lambda b: (b.scope_span, -b.decl_start))


def binding_for_node(
    bindings: List[LocalBinding], start_byte: int, end_byte: int
) -> Optional[LocalBinding]:
    """Binding whose declaration name node covers the given byte range."""
    for b in bindings:
        nodes = b.nodes or ((b.node,) if b.node is not None else ())
        for node in nodes:
            if node.start_byte == start_byte and node.end_byte == end_byte:
                return b
    return None


def binding_occurrences(
    root: Any,
    source: bytes,
    bindings: List[LocalBinding],
    binding: LocalBinding,
) -> List[Any]:
    """Identifier nodes that refer to *binding* (declaration included)."""
    by_decl: Dict[Tuple[int, int], LocalBinding] = {}
    for b in bindings:
        nodes = b.nodes or ((b.node,) if b.node is not None else ())
        for node in nodes:
            by_decl[(node.start_byte, node.end_byte)] = b
    found: Dict[Tuple[int, int], Any] = {}
    decl_nodes = binding.nodes or ((binding.node,) if binding.node is not None else ())
    for node in decl_nodes:
        found[(node.start_byte, node.end_byte)] = node
    stack = [root]
    while stack:
        node = stack.pop()
        inside = binding.scope_start <= node.start_byte and node.end_byte <= binding.scope_end
        if node.end_byte <= binding.scope_start or node.start_byte >= binding.scope_end:
            inside = False
        if node.type in IDENTIFIER_TYPES:
            key = (node.start_byte, node.end_byte)
            decl_binding = by_decl.get(key)
            if decl_binding is not None:
                if decl_binding == binding:
                    found[key] = node
                continue
            if not inside:
                continue
            if _text(source, node) != binding.name:
                continue
            resolved = resolve_binding(bindings, binding.name, node.start_byte)
            if resolved == binding:
                found[key] = node
            continue
        if not inside and not (node.start_byte <= binding.scope_start and node.end_byte >= binding.scope_end):
            # Still need to reach declaration nodes outside the scope range.
            if not decl_nodes:
                continue
            if any(
                node.start_byte <= dn.start_byte and dn.end_byte <= node.end_byte
                for dn in decl_nodes
            ):
                pass
            else:
                continue
        for child in node.named_children:
            stack.append(child)
    return sorted(found.values(), key=lambda n: (n.start_byte, n.end_byte))
