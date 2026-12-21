"""Tests for syntax diagnostics and unused/mut/import hints."""

from __future__ import annotations

from typing import Any, Dict, List

from rattle_lsp.diagnostics import MAX_DIAGNOSTICS, collect_syntax_diagnostics
from rattle_lsp.parser import parse_bytes
from rattle_lsp.text import Document


def _diags(source: str, include_hints: bool = True) -> List[Dict[str, Any]]:
    document = Document(source, "x.rt")
    tree = parse_bytes(document.source_bytes)
    return collect_syntax_diagnostics(
        document, tree.root_node, include_hints=include_hints
    )


def _positions(source: str, needle: str) -> Dict[str, int]:
    index = source.index(needle)
    line = source[:index].count("\n")
    line_start = source.rfind("\n", 0, index) + 1
    return {"line": line, "character": index - line_start}


def test_missing_semicolon_is_named():
    # `let X = 1` at block tail is a let_expression in tree-sitter-rattle
    # >= 0.1.7 (Rattle's expression `let`), so use a const item here.
    diags = _diags("fn f() -> u8 { const X: u8 = 1 }\n", include_hints=False)
    assert diags
    assert any("syntax error: expected ';'" == d["message"] for d in diags)
    assert all(d["severity"] == 1 and d["code"] == "syntax" for d in diags)


def test_missing_closing_brace_is_named():
    diags = _diags("struct S { a: u8\n", include_hints=False)
    assert any("expected '}'" in d["message"] for d in diags)


def test_unused_variable_hint():
    source = "fn f() -> u8 { let unused = 1; 0 }\n"
    diags = _diags(source)
    hints = [d for d in diags if d["code"] == "unused-variable"]
    assert len(hints) == 1
    hint = hints[0]
    assert hint["severity"] == 4
    assert hint["tags"] == [1]
    assert hint["message"] == "unused variable `unused`"
    assert hint["range"]["start"] == _positions(source, "unused")


def test_used_variable_has_no_hint():
    assert _diags("fn f() -> u8 { let used = 1; used }\n") == []


def test_underscore_variable_has_no_hint():
    assert _diags("fn f() -> u8 { let _ignored = 1; 0 }\n") == []


def test_unused_mut_hint():
    source = "fn f() -> u8 { let mut count = 1; count }\n"
    hints = [d for d in _diags(source) if d["code"] == "unused-mut"]
    assert len(hints) == 1
    assert hints[0]["message"] == "`count` does not need to be mutable"
    assert hints[0]["severity"] == 4


def test_reassigned_mut_has_no_hint():
    assert _diags("fn f() -> u8 { let mut c = 1; c = 2; c }\n") == []


def test_unused_mut_variable_only_reports_unused_variable():
    diags = _diags("fn f() -> u8 { let mut temp = 1; 0 }\n")
    codes = [d["code"] for d in diags]
    assert codes == ["unused-variable"]


def test_unused_import_hint():
    source = "use helpers::run;\nfn f() -> u8 { 0 }\n"
    hints = [d for d in _diags(source) if d["code"] == "unused-import"]
    assert len(hints) == 1
    assert hints[0]["message"] == "unused import `run`"
    assert hints[0]["range"]["start"] == _positions(source, "run;")


def test_used_import_has_no_hint():
    assert _diags("use helpers::run;\nfn f() -> u8 { run() }\n") == []


def test_grouped_and_aliased_imports():
    source = "use helpers::{a, b as c};\nfn f() -> u8 { a }\n"
    hints = [d for d in _diags(source) if d["code"] == "unused-import"]
    assert [h["message"] for h in hints] == ["unused import `c`"]
    assert hints[0]["range"]["start"] == _positions(source, "c};")


def test_wildcard_import_is_not_reported():
    assert _diags("use helpers::*;\nfn f() -> u8 { 0 }\n") == []


def test_diagnostics_are_capped():
    body = "".join(f"    let u{i} = {i};\n" for i in range(60))
    source = "fn f() -> u8 {\n" + body + "    0\n}\n"
    diags = _diags(source)
    assert len(diags) == MAX_DIAGNOSTICS
    assert all(d["code"] == "unused-variable" for d in diags)
