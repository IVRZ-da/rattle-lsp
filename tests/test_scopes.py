"""Tests for scope-aware local binding resolution (rattle_lsp.scopes)."""

from __future__ import annotations

import pytest

from rattle_lsp.parser import parse_bytes
from rattle_lsp.scopes import (
    LocalBinding,
    binding_occurrences,
    collect_local_bindings,
    resolve_binding,
    visible_bindings,
)


def _tree(source: str):
    data = source.encode("utf-8")
    return parse_bytes(data).root_node, data


def _offset(data: bytes, needle: str, occurrence: int = 0) -> int:
    idx = 0
    start = 0
    for _ in range(occurrence + 1):
        idx = data.index(needle.encode("utf-8"), start)
        start = idx + 1
    return idx


def _resolve(source: str, name: str, needle: str, offset_in_needle: int = 0):
    root, data = _tree(source)
    position = _offset(data, needle) + offset_in_needle
    bindings = collect_local_bindings(root, data)
    return resolve_binding(bindings, name, position)


def test_parameter_visible_in_body_and_contract() -> None:
    source = "fn f(n: u32) -> u32 requires { n > 0 } { n }\n"
    contract = _resolve(source, "n", "n > 0")
    assert contract is not None and contract.kind == "param"
    body = _resolve(source, "n", "{ n }", 2)
    assert body is not None and body.kind == "param"


def test_parameter_not_visible_outside_function() -> None:
    source = "fn f(n: u32) { n }\nfn g() { n }\n"
    assert _resolve(source, "n", "g() { n }", 6) is None


def test_let_visible_after_declaration_not_in_own_initializer() -> None:
    source = "fn f(a: u32) { let x = a; let x = x + 1; { x } }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    outer = resolve_binding(bindings, "x", _offset(data, "x + 1"))
    assert outer is not None
    assert outer.decl_start == _offset(data, "let x = a") + 4
    inner = resolve_binding(bindings, "x", _offset(data, "{ x }") + 2)
    assert inner is not None and inner.decl_start > outer.decl_start


def test_let_not_visible_before_declaration() -> None:
    source = "fn f() { { let y = 1; } let z = y; }\n"
    assert _resolve(source, "y", "y;", 0) is None


def test_let_scope_ends_with_block() -> None:
    source = "fn f() { if c { let y = 1; y } else { y } }\n"
    assert _resolve(source, "y", "y } else") is not None
    assert _resolve(source, "y", "{ y } }", 2) is None


def test_destructuring_tuple_and_struct_patterns() -> None:
    source = (
        "fn f(p: Point) { let (a, b) = t; let Point { px: c, py } = p; a + b + c + py }\n"
    )
    for name, needle, off in (
        ("a", "a + b", 0),
        ("b", "+ b", 2),
        ("c", "+ c", 2),
        ("py", "+ py", 2),
    ):
        assert _resolve(source, name, needle, off) is not None, name
    # field names of the pattern are not bindings
    assert _resolve(source, "px", "px") is None
    # the path in struct_pattern is not a binding
    assert _resolve(source, "Point", "Point") is None


@pytest.mark.parametrize(
    "source, name, inside, inside_off, outside, outside_off",
    [
        (
            "fn f(xs: u32) { for i in 0..xs { let z = i; } i }",
            "i",
            "let z = i",
            8,
            "} i }",
            2,
        ),
        (
            "fn f(o: Opt) { if let Some(v) = o { v } else { v } }",
            "v",
            "{ v } else",
            2,
            "else { v }",
            7,
        ),
        (
            "fn f(it: It) { while let Some(w) = it.next() { w } w }",
            "w",
            "{ w }",
            2,
            "} w }",
            2,
        ),
    ],
)
def test_for_and_let_condition_scopes(
    source: str,
    name: str,
    inside: str,
    inside_off: int,
    outside: str,
    outside_off: int,
) -> None:
    assert _resolve(source, name, inside, inside_off) is not None
    assert _resolve(source, name, outside, outside_off) is None


def test_for_value_expression_outside_loop_binding() -> None:
    source = "fn f(i: u32) { for i in 0..i { i } }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    pos = _offset(data, "0..i") + 3
    resolved = resolve_binding(bindings, "i", pos)
    assert resolved is not None and resolved.kind == "param"


def test_let_chain_bindings_in_condition() -> None:
    # tree-sitter-rattle >= 0.1.7 parses `let` in conditions as let_expression
    # nodes inside binary_expression chains; both patterns must be visible in
    # the consequence block.
    source = (
        "fn f(x: Opt, y: Opt) { if let Some(a) = x && let Some(b) = y { a + b } }\n"
    )
    assert _resolve(source, "a", "a + b") is not None
    assert _resolve(source, "b", "+ b", 2) is not None
    assert _resolve(source, "a", "x &&") is None


def test_match_arm_bindings_are_per_arm() -> None:
    source = "fn f(x: Opt) { match x { Some(val) => val, None => val, other => other } }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    val_bindings = [b for b in bindings if b.name == "val"]
    assert len(val_bindings) == 1
    assert (
        resolve_binding(bindings, "val", _offset(data, "=> val, None") + 3)
        == val_bindings[0]
    )
    assert resolve_binding(bindings, "val", _offset(data, "None => val") + 8) is None
    assert not [b for b in bindings if b.name == "None"]
    other = resolve_binding(bindings, "other", _offset(data, "=> other") + 3)
    assert other is not None and other.kind == "match"


def test_match_or_pattern_bindings() -> None:
    source = "fn f(x: E) { match x { A(v) | B(v) => v } }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    v_bindings = [b for b in bindings if b.name == "v"]
    assert len(v_bindings) == 1
    resolved = resolve_binding(bindings, "v", _offset(data, "=> v") + 3)
    assert resolved is not None
    nodes = binding_occurrences(root, data, bindings, resolved)
    assert [data[n.start_byte : n.end_byte] for n in nodes] == [b"v", b"v", b"v"]


def test_closure_parameters() -> None:
    source = "fn f() { let g = |k: u32, (m, n)| k + m + n; }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    for name, needle, off in (("k", "k + m", 0), ("m", "+ m", 2), ("n", "+ n", 2)):
        resolved = resolve_binding(bindings, name, _offset(data, needle) + off)
        assert resolved is not None and resolved.kind == "closure_param", name
    assert resolve_binding(bindings, "k", _offset(data, "; }")) is None


def test_shadowing_inner_scope_wins() -> None:
    source = "fn f(a: u32) { let x = a; { let x = a + 1; x } x }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    inner = resolve_binding(bindings, "x", _offset(data, "; x }") + 2)
    assert inner is not None
    assert inner.decl_start == _offset(data, "let x = a + 1") + 4
    outer = resolve_binding(bindings, "x", _offset(data, "} x }") + 2)
    assert outer is not None and outer.decl_start == _offset(data, "let x = a") + 4


def test_occurrences_respect_scope_and_fields() -> None:
    source = (
        "fn alpha(n: u32) -> u32 {\n"
        "    let x = n;\n"
        "    x + n\n"
        "}\n"
        "fn beta(m: u32) -> u32 {\n"
        "    let x = m + 1;\n"
        "    p.x + x\n"
        "}\n"
    )
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    pos = _offset(data, "x + n")
    alpha_x = resolve_binding(bindings, "x", pos)
    assert alpha_x is not None
    nodes = binding_occurrences(root, data, bindings, alpha_x)
    texts = [(n.start_byte, data[n.start_byte : n.end_byte]) for n in nodes]
    assert [t for _, t in texts] == [b"x", b"x"]
    assert texts[1][0] == pos
    for node, _ in texts:
        assert resolve_binding(bindings, "x", node) in (alpha_x, None)


def test_binding_occurrences_handles_shadowing_and_initializer() -> None:
    source = "fn f(a: u32) { let x = a; let y = x + 1; let x = x + 2; x }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    first_x = resolve_binding(bindings, "x", _offset(data, "x + 1"))
    # inner let is not yet visible in its own initializer -> resolves to first_x
    assert resolve_binding(bindings, "x", _offset(data, "x + 2")) == first_x
    second_x = resolve_binding(bindings, "x", _offset(data, "; x }") + 2)
    assert first_x is not None and second_x is not None and first_x != second_x
    first_nodes = binding_occurrences(root, data, bindings, first_x)
    assert len(first_nodes) == 3  # decl + x in y init + x in own re-let init
    second_nodes = binding_occurrences(root, data, bindings, second_x)
    assert [data[n.start_byte : n.end_byte] for n in second_nodes] == [b"x", b"x"]


def test_visible_bindings_ranges() -> None:
    source = "fn f(a: u32) { a }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    inside = visible_bindings(bindings, _offset(data, "{ a }") + 2)
    assert [b.name for b in inside] == ["a"]
    assert visible_bindings(bindings, 0) == []


def test_binding_dataclass_is_hashable_by_range() -> None:
    source = "fn f(a: u32) { a }\n"
    root, data = _tree(source)
    bindings = collect_local_bindings(root, data)
    assert isinstance(bindings[0], LocalBinding)
    assert len(set(bindings)) == len(bindings)
