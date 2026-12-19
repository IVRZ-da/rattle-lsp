"""Feature tests: definition, references, highlight, hover, rename, completion, tokens."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from rattle_lsp.server import Server

SOURCE = """// Point with two coordinates.
pub struct Point {
    x: u8,
    y: u8,
}

/// Adds the value to itself.
pub fn helper(v: u8) -> u8
    requires { v > 0 }
    ensures { result ≡ v }
{
    let doubled = v + v;
    doubled
}

fn caller() -> u8 {
    helper(3)
}
"""


def _pos(text: str, needle: str, occurrence: int = 0) -> Dict[str, int]:
    index = -1
    for _ in range(occurrence + 1):
        index = text.index(needle, index + 1)
    line = text[:index].count("\n")
    line_start = text.rfind("\n", 0, index) + 1
    return {"line": line, "character": index - line_start}


class _Client:
    def __init__(self, tmp_path: Path, files: Dict[str, str]):
        self.root = tmp_path
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding="utf-8")
        self.out = io.BytesIO()
        self.server = Server(self.out)
        self._id = 0
        self._request(
            "initialize", {"rootUri": tmp_path.as_uri()}
        )

    def _request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._id += 1
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        )
        assert response is not None
        return response

    def result(self, method: str, params: Dict[str, Any]) -> Any:
        response = self._request(method, params)
        assert "result" in response, response
        return response["result"]

    def error(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        response = self._request(method, params)
        assert "error" in response, response
        return response["error"]

    def open(self, name: str, text: str = SOURCE) -> str:
        path = self.root / name
        uri = path.as_uri()
        self.server.handle(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/didOpen",
                "params": {
                    "textDocument": {
                        "uri": uri,
                        "languageId": "rattle",
                        "version": 1,
                        "text": text,
                    }
                },
            }
        )
        return uri

    def td(self, uri: str, position: Dict[str, int], extra: Dict[str, Any] | None = None):
        params: Dict[str, Any] = {"textDocument": {"uri": uri}, "position": position}
        if extra:
            params.update(extra)
        return params


@pytest.fixture()
def client(tmp_path):
    return _Client(tmp_path, {"a.rt": SOURCE})


def test_definition_on_function_call(client):
    uri = client.open("a.rt")
    response = client.result(
        "textDocument/definition", client.td(uri, _pos(SOURCE, "helper(3)"))
    )
    assert response
    assert response[0]["uri"].endswith("a.rt")
    assert response[0]["range"]["start"]["line"] == _pos(SOURCE, "pub fn helper")["line"]


def test_definition_local_variable(client):
    uri = client.open("a.rt")
    position = _pos(SOURCE, "doubled", occurrence=1)  # usage line
    response = client.result("textDocument/definition", client.td(uri, position))
    assert response
    assert response[0]["uri"].endswith("a.rt")
    assert response[0]["range"]["start"]["line"] == _pos(SOURCE, "doubled")["line"]


def test_definition_outside_code_is_none(client):
    uri = client.open("a.rt")
    # inside the AnTT contract body (opaque) -> must not resolve
    position = _pos(SOURCE, "v > 0")
    assert client.result("textDocument/definition", client.td(uri, position)) is None
    # inside a comment -> must not resolve
    position = _pos(SOURCE, "Point with two")
    assert client.result("textDocument/definition", client.td(uri, position)) is None


def test_references_and_declaration_toggle(client):
    uri = client.open("a.rt")
    position = _pos(SOURCE, "helper(3)")
    with_decl = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": True}}),
    )
    without_decl = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": False}}),
    )
    assert len(with_decl) >= 2
    assert len(without_decl) == len(with_decl) - 1


def test_references_across_files(tmp_path):
    client = _Client(
        tmp_path,
        {
            "lib.rt": "pub fn shared() -> u8 { 1 }\n",
            "app.rt": "fn main() -> u8 {\n    shared()\n}\n",
        },
    )
    uri = client.open("app.rt", "fn main() -> u8 {\n    shared()\n}\n")
    refs = client.result(
        "textDocument/references",
        {
            "textDocument": {"uri": uri},
            "position": {"line": 1, "character": 5},
            "context": {"includeDeclaration": True},
        },
    )
    assert {r["uri"].rsplit("/", 1)[-1] for r in refs} == {"lib.rt", "app.rt"}


def test_document_highlight(client):
    uri = client.open("a.rt")
    highlights = client.result(
        "textDocument/documentHighlight", client.td(uri, _pos(SOURCE, "helper(3)"))
    )
    assert len(highlights) == 2
    assert all(h["kind"] == 1 for h in highlights)


def test_hover_function_keyword_primitive(client):
    uri = client.open("a.rt")
    hover = client.result("textDocument/hover", client.td(uri, _pos(SOURCE, "helper(3)")))
    assert hover is not None
    value = hover["contents"]["value"]
    assert "pub fn helper" in value and "Adds the value to itself." in value

    keyword = client.result(
        "textDocument/hover", client.td(uri, _pos(SOURCE, "requires"))
    )
    assert "Rattle keyword" in keyword["contents"]["value"]

    primitive = client.result(
        "textDocument/hover", client.td(uri, _pos(SOURCE, "u8"))
    )
    assert "Primitive type" in primitive["contents"]["value"]


def test_hover_unknown_and_in_comment_none(client):
    uri = client.open("a.rt")
    assert client.result("textDocument/hover", client.td(uri, _pos(SOURCE, "Point with two"))) is None
    unused = "fn f() { does_not_exist() }\n"
    uri2 = client.open("b.rt", unused)
    assert client.result("textDocument/hover", client.td(uri2, _pos(unused, "does_not_exist"))) is None


def test_prepare_rename_and_rename(client):
    uri = client.open("a.rt")
    position = _pos(SOURCE, "helper(3)")
    prepared = client.result("textDocument/prepareRename", client.td(uri, position))
    assert prepared["placeholder"] == "helper"

    edit = client.result(
        "textDocument/rename",
        client.td(uri, position, {"newName": "renamed"}),
    )
    changes = edit["changes"]
    assert len(changes) == 1
    edits = list(changes.values())[0]
    assert len(edits) == 2
    assert all(e["newText"] == "renamed" for e in edits)
    lines = {e["range"]["start"]["line"] for e in edits}
    assert _pos(SOURCE, "pub fn helper")["line"] in lines
    assert _pos(SOURCE, "helper(3)")["line"] in lines


def test_rename_invalid_name_is_rpc_error(client):
    uri = client.open("a.rt")
    position = _pos(SOURCE, "helper(3)")
    error = client.error(
        "textDocument/rename", client.td(uri, position, {"newName": "not valid"})
    )
    assert error["code"] == -32602
    kw_error = client.error(
        "textDocument/rename", client.td(uri, position, {"newName": "fn"})
    )
    assert kw_error["code"] == -32602


def test_completion_contains_keywords_symbols_primitives(client):
    uri = client.open("a.rt")
    comp = client.result(
        "textDocument/completion",
        {"textDocument": {"uri": uri}, "position": _pos(SOURCE, "helper(3)")},
    )
    labels = {item["label"] for item in comp["items"]}
    assert {"requires", "ensures", "helper", "doubled", "u8", "Point"} <= labels


def test_folding_range(client):
    uri = client.open("a.rt")
    folds = client.result("textDocument/foldingRange", {"textDocument": {"uri": uri}})
    assert folds
    helper_line = _pos(SOURCE, "pub fn helper")["line"]
    assert any(f["startLine"] <= helper_line <= f["endLine"] for f in folds)
    assert all(f["endLine"] > f["startLine"] for f in folds)


def test_selection_range_nested(client):
    uri = client.open("a.rt")
    positions = [_pos(SOURCE, "helper(3)")]
    ranges = client.result(
        "textDocument/selectionRange",
        {"textDocument": {"uri": uri}, "positions": positions},
    )
    assert len(ranges) == 1
    node = ranges[0]
    depths = 0
    while "parent" in node:
        inner = node["range"]
        outer = node["parent"]["range"]
        assert (
            outer["start"]["line"],
            outer["start"]["character"],
        ) <= (
            inner["start"]["line"],
            inner["start"]["character"],
        )
        node = node["parent"]
        depths += 1
    assert depths >= 2


def test_selection_range_handles_eof_position(client):
    uri = client.open("a.rt")
    ranges = client.result(
        "textDocument/selectionRange",
        {
            "textDocument": {"uri": uri},
            "positions": [{"line": len(SOURCE.split("\n")), "character": 0}],
        },
    )
    assert len(ranges) == 1 and "range" in ranges[0]


def test_semantic_tokens_shape_and_content(client):
    uri = client.open("a.rt")
    result = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    data = result["data"]
    assert data and len(data) % 5 == 0
    decoded = []
    line = 0
    col = 0
    for i in range(0, len(data), 5):
        d_line, d_col, length, token_type, modifiers = data[i : i + 5]
        line += d_line
        col = d_col if d_line else col + d_col
        assert 0 <= token_type <= 13
        assert length > 0
        decoded.append((line, col, length, token_type, modifiers))
    # There must be keyword and comment/identifier tokens.
    types = {t[3] for t in decoded}
    assert 0 in types  # keyword
    assert len(types) >= 3
    # declaration modifier set on the `helper` definition name
    helper_line = _pos(SOURCE, "pub fn helper")["line"]
    assert any(t[0] == helper_line and t[4] == 1 for t in decoded)


# ---------------------------------------------------------------------------
# scope-aware local navigation / rename (rs2)
# ---------------------------------------------------------------------------
LOCAL_SOURCE = """fn alpha(n: u32) -> u32 {
    let x = n;
    x + n
}

fn beta(m: u32) -> u32 {
    let x = m + 1;
    p.x + x
}
"""


def test_local_rename_only_touches_binding_scope(client):
    uri = client.open("s.rt", LOCAL_SOURCE)
    position = _pos(LOCAL_SOURCE, "x + n")
    edit = client.result(
        "textDocument/rename", client.td(uri, position, {"newName": "y"})
    )
    assert list(edit["changes"]) == [uri]
    edits = edit["changes"][uri]
    lines = sorted(e["range"]["start"]["line"] for e in edits)
    assert lines == [
        _pos(LOCAL_SOURCE, "let x = n")["line"],
        _pos(LOCAL_SOURCE, "x + n")["line"],
    ]
    assert all(e["newText"] == "y" for e in edits)
    # the same-named local and field in beta stayed untouched
    beta_line = _pos(LOCAL_SOURCE, "fn beta")["line"]
    assert beta_line + 1 not in lines and beta_line + 2 not in lines


def test_local_rename_from_declaration(client):
    uri = client.open("s.rt", LOCAL_SOURCE)
    position = _pos(LOCAL_SOURCE, "let x = n")
    position["character"] += 4  # the declared name x
    edit = client.result(
        "textDocument/rename", client.td(uri, position, {"newName": "y"})
    )
    edits = edit["changes"][uri]
    lines = sorted(e["range"]["start"]["line"] for e in edits)
    assert lines == [
        _pos(LOCAL_SOURCE, "let x = n")["line"],
        _pos(LOCAL_SOURCE, "x + n")["line"],
    ]


def test_local_references_and_hover_scope(client):
    uri = client.open("s.rt", LOCAL_SOURCE)
    position = _pos(LOCAL_SOURCE, "x + n")
    with_decl = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": True}}),
    )
    without_decl = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": False}}),
    )
    assert len(with_decl) == 2 and len(without_decl) == 1
    assert {r["uri"] for r in with_decl} == {uri}
    hover = client.result("textDocument/hover", client.td(uri, position))
    assert "local binding" in hover["contents"]["value"]


def test_definition_and_references_for_loop_binding(client):
    source = "fn f(xs: u32) -> u32 {\n    for i in 0..xs {\n        let z = i;\n    }\n    0\n}\n"
    uri = client.open("loop.rt", source)
    position = _pos(source, "i;")
    definition = client.result("textDocument/definition", client.td(uri, position))
    assert definition
    assert definition[0]["range"]["start"]["line"] == _pos(source, "for i")["line"]
    refs = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": True}}),
    )
    assert len(refs) == 2
    refs_no_decl = client.result(
        "textDocument/references",
        client.td(uri, position, {"context": {"includeDeclaration": False}}),
    )
    assert len(refs_no_decl) == 1


def test_rename_loop_variable_not_parameter(client):
    source = (
        "fn f(i: u32) -> u32 {\n"
        "    for i in 0..i {\n"
        "        let z = i;\n"
        "    }\n"
        "    i\n"
        "}\n"
    )
    uri = client.open("loop2.rt", source)
    position = _pos(source, "i;")
    edit = client.result(
        "textDocument/rename", client.td(uri, position, {"newName": "j"})
    )
    edits = edit["changes"][uri]
    lines = sorted(e["range"]["start"]["line"] for e in edits)
    assert lines == [
        _pos(source, "for i")["line"],
        _pos(source, "let z = i")["line"],
    ]
    assert _pos(source, "fn f(i")["line"] not in lines
    assert _pos(source, "    i\n}")["line"] not in lines


def test_definition_on_field_does_not_resolve_local(client):
    source = (
        "struct Point { x: u8 }\n"
        "fn f() -> u8 {\n"
        "    let x = 1;\n"
        "    p.x\n"
        "}\n"
    )
    uri = client.open("field.rt", source)
    position = _pos(source, "p.x")
    position["character"] += 2  # the field x
    definition = client.result("textDocument/definition", client.td(uri, position))
    assert definition
    assert definition[0]["range"]["start"]["line"] == _pos(source, "struct Point")["line"]
    hover = client.result("textDocument/hover", client.td(uri, position))
    assert hover is not None
    assert "local binding" not in hover["contents"]["value"]


def test_local_references_stay_in_document(tmp_path):
    client = _Client(
        tmp_path,
        {
            "lib.rt": "pub fn f() -> u32 { let x = 1; x }\n",
            "caller.rt": "fn g() -> u32 { let x = 2; x }\n",
        },
    )
    source = "fn g() -> u32 { let x = 2; x }\n"
    uri = client.open("caller.rt", source)
    refs = client.result(
        "textDocument/references",
        client.td(uri, _pos(source, "x }\n"), {"context": {"includeDeclaration": True}}),
    )
    assert {r["uri"] for r in refs} == {uri}
    assert len(refs) == 2


def test_item_rename_skips_shadowing_local(client):
    source = (
        "fn helper() -> u8 { 1 }\n"
        "fn g() -> u8 {\n"
        "    let helper = 2;\n"
        "    helper\n"
        "}\n"
        "fn h() -> u8 {\n"
        "    helper()\n"
        "}\n"
    )
    uri = client.open("shadow.rt", source)
    position = _pos(source, "fn helper")
    position["character"] += 3
    edit = client.result(
        "textDocument/rename", client.td(uri, position, {"newName": "renamed"})
    )
    edits = edit["changes"][uri]
    lines = sorted(e["range"]["start"]["line"] for e in edits)
    assert lines == [
        _pos(source, "fn helper")["line"],
        _pos(source, "    helper()")["line"],
    ]


# ---------------------------------------------------------------------------
# completion: cap flag, prefix/context filter, keyword cleanup (rs3)
# ---------------------------------------------------------------------------
def test_completion_prefix_filter(client):
    source = "fn helper() -> u8 { 1 }\nfn f() -> u8 { hel }\n"
    uri = client.open("comp.rt", source)
    position = _pos(source, "hel }")
    position["character"] += 3
    result = client.result(
        "textDocument/completion", {"textDocument": {"uri": uri}, "position": position}
    )
    labels = [item["label"] for item in result["items"]]
    assert "helper" in labels
    assert all(label.lower().startswith("hel") for label in labels)
    assert result["isIncomplete"] is False


def test_completion_after_dot_is_member_context(client):
    source = "struct Point { px: u8 }\nfn f(p: Point) {\n    p.\n}\n"
    uri = client.open("member.rt", source)
    position = _pos(source, "p.\n")
    position["character"] += 2
    result = client.result(
        "textDocument/completion", {"textDocument": {"uri": uri}, "position": position}
    )
    labels = [item["label"] for item in result["items"]]
    assert "px" in labels
    assert "fn" not in labels and "let" not in labels


def test_completion_after_coloncolon_is_member_context(client):
    source = "mod m { pub fn go() -> u8 { 1 } }\nfn f() -> u8 { m:: }\n"
    uri = client.open("path.rt", source)
    position = _pos(source, "m:: }")
    position["character"] += 3
    result = client.result(
        "textDocument/completion", {"textDocument": {"uri": uri}, "position": position}
    )
    labels = [item["label"] for item in result["items"]]
    assert "go" in labels
    assert "fn" not in labels and "struct" not in labels


def test_completion_isincomplete_when_truncated(tmp_path):
    source = "".join(
        f"fn symbol_{i:03d}() -> u8 {{ 1 }}\n" for i in range(450)
    )
    client = _Client(tmp_path, {"many.rt": source})
    uri = client.open("many.rt", source)
    result = client.result(
        "textDocument/completion",
        {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 0}},
    )
    assert result["isIncomplete"] is True
    assert len(result["items"]) == 400


def test_keywords_const_entry_has_pointer_description():
    from rattle_lsp.features import KEYWORDS

    assert KEYWORDS["const"] == "Constant item or const pointer."
    const_items = [w for w in KEYWORDS if w == "const" and not w.endswith("!")]
    assert len(const_items) == 1


# ---------------------------------------------------------------------------
# semantic tokens: cache, range, delta, scope-aware types (rs7)
# ---------------------------------------------------------------------------
def _decode_semantic(data):
    out = []
    line = 0
    col = 0
    for i in range(0, len(data), 5):
        delta_line, delta_col, length, token_type, mods = data[i : i + 5]
        line += delta_line
        col = delta_col if delta_line else col + delta_col
        out.append((line, col, length, token_type, mods))
    return out


def _token_at(tokens, position):
    for token in tokens:
        if token[0] == position["line"] and token[1] == position["character"]:
            return token
    raise AssertionError(f"no token at {position}")


def test_semantic_tokens_cached_per_document(client, monkeypatch):
    uri = client.open("a.rt")
    import rattle_lsp.features as features_mod

    calls = {"n": 0}
    original = features_mod.sym.extract_definitions

    def counting(document, root):
        calls["n"] += 1
        return original(document, root)

    monkeypatch.setattr(features_mod.sym, "extract_definitions", counting)
    first = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    after_first = calls["n"]
    assert after_first >= 1
    assert first["data"]
    assert "resultId" in first
    second = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    assert calls["n"] == after_first  # cached, no second extraction
    assert second["data"] == first["data"]
    # didChange creates a new Document/tree -> tokens recomputed
    client.server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": SOURCE + "\nfn extra() -> u8 { 1 }\n"}],
            },
        }
    )
    third = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    assert calls["n"] > after_first
    assert third["data"] != first["data"]


def test_semantic_tokens_range_filters_to_requested_lines(client):
    uri = client.open("a.rt")
    line = _pos(SOURCE, "helper(3)")["line"]
    result = client.result(
        "textDocument/semanticTokens/range",
        {
            "textDocument": {"uri": uri},
            "range": {
                "start": {"line": line, "character": 0},
                "end": {"line": line + 1, "character": 0},
            },
        },
    )
    tokens = _decode_semantic(result["data"])
    assert tokens
    assert {token[0] for token in tokens} == {line}
    assert any(token[3] == 4 for token in tokens)  # helper -> function


def test_semantic_tokens_delta_unchanged_and_changed(client):
    uri = client.open("a.rt")
    full = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    same = client.result(
        "textDocument/semanticTokens/full/delta",
        {"textDocument": {"uri": uri}, "previousResultId": full["resultId"]},
    )
    assert same["edits"] == []

    new_source = SOURCE + "\nfn extra() -> u8 { 1 }\n"
    client.server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": new_source}],
            },
        }
    )
    delta = client.result(
        "textDocument/semanticTokens/full/delta",
        {"textDocument": {"uri": uri}, "previousResultId": full["resultId"]},
    )
    current = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    assert len(delta["edits"]) == 1
    edit = delta["edits"][0]
    assert edit["start"] == 0
    assert edit["deleteCount"] == len(full["data"])
    assert edit["data"] == current["data"]
    assert delta["resultId"] != full["resultId"]


def test_semantic_tokens_delta_unknown_previous_returns_full(client):
    uri = client.open("a.rt")
    response = client.result(
        "textDocument/semanticTokens/full/delta",
        {"textDocument": {"uri": uri}, "previousResultId": "unbekannt"},
    )
    assert "data" in response and "resultId" in response
    full = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    assert response["data"] == full["data"]


def test_semantic_token_types_for_params_and_locals(client):
    source = "fn f(a: u8) -> u8 {\n    let b = a;\n    b\n}\n"
    uri = client.open("loc.rt", source)
    result = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    tokens = _decode_semantic(result["data"])
    param_decl = _token_at(tokens, _pos(source, "a: u8"))
    assert param_decl[3] == 10 and param_decl[4] == 1  # parameter, declaration
    local_decl = _token_at(tokens, _pos(source, "b = a"))
    assert local_decl[3] == 9 and local_decl[4] == 1  # variable, declaration
    param_use_pos = _pos(source, "= a")
    param_use_pos["character"] += 2
    param_use = _token_at(tokens, param_use_pos)
    assert param_use[0] == local_decl[0]
    assert param_use[3] == 10 and param_use[4] == 0
    local_use = _token_at(tokens, {**_pos(source, "b\n}"), "character": 4})
    assert local_use[3] == 9 and local_use[4] == 0


def test_semantic_token_types_for_property_and_type(client):
    source = "struct P { field: u8 }\nfn f(p: P) -> u8 { p.field }\n"
    uri = client.open("prop.rt", source)
    result = client.result(
        "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}
    )
    tokens = _decode_semantic(result["data"])
    field_decl = _token_at(tokens, _pos(source, "field: u8"))
    assert field_decl[3] == 11 and field_decl[4] == 1  # property
    field_use_pos = _pos(source, "p.field")
    field_use_pos["character"] += 2
    field_use = _token_at(tokens, field_use_pos)
    assert field_use[3] == 11 and field_use[4] == 0
    param_type = _token_at(tokens, _pos(source, "P) ->"))
    assert param_type[3] == 8  # type


# ---------------------------------------------------------------------------
# signature help (rs8)
# ---------------------------------------------------------------------------
SIG_SOURCE = (
    "fn add(a: u32, b: u32) -> u32\n"
    "    requires { a > 0 }\n"
    "{\n"
    "    a + b\n"
    "}\n"
    "\n"
    "fn main() -> u32 {\n"
    "    add(1, )\n"
    "}\n"
)


def test_signature_help_lists_params_contract_and_active_parameter(client):
    uri = client.open("sig.rt", SIG_SOURCE)
    position = _pos(SIG_SOURCE, "1, )")
    position["character"] += 3  # right before ')'
    result = client.result("textDocument/signatureHelp", client.td(uri, position))
    assert result is not None
    assert result["activeParameter"] == 1
    assert result["activeSignature"] == 0
    signature = result["signatures"][0]
    assert "fn add" in signature["label"]
    assert [p["label"] for p in signature["parameters"]] == ["a: u32", "b: u32"]
    assert "requires" in signature["documentation"]["value"]


def test_signature_help_active_parameter_zero_after_first_arg(client):
    uri = client.open("sig.rt", SIG_SOURCE)
    position = _pos(SIG_SOURCE, "(1, )")
    position["character"] += 2  # right after the '1'
    result = client.result("textDocument/signatureHelp", client.td(uri, position))
    assert result is not None
    assert result["activeParameter"] == 0


def test_signature_help_nested_calls_resolve_innermost(client):
    source = (
        "fn inner(x: u64) -> u64 { x }\n"
        "fn outer(x: u64, y: u64) -> u64 { x + y }\n"
        "fn main() -> u64 { outer(inner(1), 2) }\n"
    )
    uri = client.open("nested.rt", source)
    inner_pos = _pos(source, "1), 2)")
    inner_pos["character"] += 1
    inner_result = client.result("textDocument/signatureHelp", client.td(uri, inner_pos))
    assert inner_result is not None
    assert "fn inner" in inner_result["signatures"][0]["label"]
    assert inner_result["activeParameter"] == 0

    outer_pos = _pos(source, "2) }")
    outer_pos["character"] += 1
    outer_result = client.result("textDocument/signatureHelp", client.td(uri, outer_pos))
    assert outer_result is not None
    assert "fn outer" in outer_result["signatures"][0]["label"]
    assert outer_result["activeParameter"] == 1


def test_signature_help_outside_call_is_none(client):
    uri = client.open("sig.rt", SIG_SOURCE)
    position = _pos(SIG_SOURCE, "a + b")
    result = client.result("textDocument/signatureHelp", client.td(uri, position))
    assert result is None


def test_signature_help_method_call_uses_field_name(client):
    source = (
        "struct P { val: u8 }\n"
        "impl P {\n"
        "    fn bump(self, by: u8) -> u8 { self.val + by }\n"
        "}\n"
        "fn main(p: P) -> u8 { p.bump(1) }\n"
    )
    uri = client.open("method.rt", source)
    position = _pos(source, "bump(1)")
    position["character"] += 5
    result = client.result("textDocument/signatureHelp", client.td(uri, position))
    assert result is not None
    assert "bump" in result["signatures"][0]["label"]
    assert result["signatures"][0]["parameters"]


# ---------------------------------------------------------------------------
# code actions (rs9)
# ---------------------------------------------------------------------------
def _code_actions(client, uri, position):
    rng = {
        "start": position,
        "end": {"line": position["line"], "character": position["character"] + 1},
    }
    return client.result(
        "textDocument/codeAction",
        {"textDocument": {"uri": uri}, "range": rng, "context": {"diagnostics": []}},
    )


def _titles(actions):
    return [action["title"] for action in actions]


def test_code_action_add_requires_and_ensures(client):
    source = "fn add(a: u32, b: u32) -> u32 {\n    a + b\n}\n"
    uri = client.open("ca.rt", source)
    actions = _code_actions(client, uri, _pos(source, "add(a: u32"))
    titles = _titles(actions)
    assert "Add requires clause" in titles
    assert "Add ensures clause" in titles
    edits = {a["title"]: a["edit"]["changes"][uri][0] for a in actions}
    assert "requires { true }" in edits["Add requires clause"]["newText"]
    assert "ensures { true }" in edits["Add ensures clause"]["newText"]
    # clause insertion happens at the body start (before the first '{')
    assert edits["Add requires clause"]["range"]["start"]["line"] == 0


def test_code_action_skips_existing_clauses(client):
    source = (
        "fn add(a: u32, b: u32) -> u32\n"
        "    requires { a > 0 }\n"
        "    ensures { result >= a }\n"
        "{\n"
        "    a + b\n"
        "}\n"
    )
    uri = client.open("ca2.rt", source)
    actions = _code_actions(client, uri, _pos(source, "add(a: u32"))
    titles = _titles(actions)
    assert "Add requires clause" not in titles
    assert "Add ensures clause" not in titles


def test_code_action_prove_block_only_inside_body(client):
    source = "fn add(a: u32) -> u32 {\n    a + 1\n}\n"
    uri = client.open("ca3.rt", source)
    in_body = _code_actions(client, uri, _pos(source, "a + 1"))
    assert "Add prove! block" in _titles(in_body)
    prove = next(a for a in in_body if a["title"] == "Add prove! block")
    edit = prove["edit"]["changes"][uri][0]
    assert "prove! { }" in edit["newText"]
    assert edit["range"]["start"]["line"] == 0
    in_signature = _code_actions(client, uri, _pos(source, "add(a: u32"))
    assert "Add prove! block" not in _titles(in_signature)


def test_code_action_insert_doc_comment_when_missing(client):
    source = "fn documented() -> u8 { 1 }\n"
    uri = client.open("ca4.rt", source)
    actions = _code_actions(client, uri, _pos(source, "documented()"))
    assert "Insert doc comment" in _titles(actions)
    doc = next(a for a in actions if a["title"] == "Insert doc comment")
    edit = doc["edit"]["changes"][uri][0]
    assert edit["newText"] == "/// \n"
    assert edit["range"]["start"] == {"line": 0, "character": 0}

    with_doc = "/// Existing doc.\nfn documented() -> u8 { 1 }\n"
    uri2 = client.open("ca5.rt", with_doc)
    actions2 = _code_actions(client, uri2, _pos(with_doc, "documented()"))
    assert "Insert doc comment" not in _titles(actions2)


def test_code_action_import_quickfix_for_unknown_identifier(client):
    source = "fn f() -> u8 {\n    unknown_fn()\n}\n"
    uri = client.open("ca6.rt", source)
    actions = _code_actions(client, uri, _pos(source, "unknown_fn"))
    assert "Add use for `unknown_fn`" in _titles(actions)
    action = next(a for a in actions if a["title"].startswith("Add use"))
    edit = action["edit"]["changes"][uri][0]
    assert edit["newText"] == "use crate::unknown_fn;\n"
    assert action["kind"] == "quickfix"


def test_code_action_no_import_for_known_item_or_local(client):
    source = (
        "fn helper() -> u8 { 1 }\n"
        "fn f() -> u8 {\n"
        "    let local = helper();\n"
        "    local\n"
        "}\n"
    )
    uri = client.open("ca7.rt", source)
    known = _titles(_code_actions(client, uri, _pos(source, "helper()")))
    assert not any(t.startswith("Add use") for t in known)
    local = _titles(_code_actions(client, uri, _pos(source, "local\n}")))
    assert not any(t.startswith("Add use") for t in local)


def test_code_action_outside_code_returns_empty(client):
    source = "// only a comment\n"
    uri = client.open("ca8.rt", source)
    actions = _code_actions(client, uri, _pos(source, "only"))
    assert actions == []


# ---------------------------------------------------------------------------
# inlay hints, implementation, typeDefinition, documentLink, folding (rs10)
# ---------------------------------------------------------------------------
def test_inlay_hints_parameter_names_at_call_sites(client):
    source = (
        "fn add(first: u32, second: u32) -> u32 { first + second }\n"
        "fn main() -> u32 { add(1, 2) }\n"
    )
    uri = client.open("ih.rt", source)
    hints = client.result(
        "textDocument/inlayHint", {"textDocument": {"uri": uri}}
    )
    by_label = {hint["label"]: hint for hint in hints}
    assert {h["label"] for h in hints} == {"first: ", "second: "}
    first_pos = _pos(source, "1, 2)")
    second_pos = {"line": first_pos["line"], "character": first_pos["character"] + 3}
    assert by_label["first: "]["position"] == first_pos
    assert by_label["second: "]["position"] == second_pos
    assert all(hint["kind"] == 2 for hint in hints)


def test_inlay_hints_skip_argument_with_same_name(client):
    source = (
        "fn add(first: u32, second: u32) -> u32 { first + second }\n"
        "fn main() -> u32 { add(first, 2) }\n"
    )
    uri = client.open("ih2.rt", source)
    hints = client.result(
        "textDocument/inlayHint", {"textDocument": {"uri": uri}}
    )
    assert [h["label"] for h in hints] == ["second: "]


def test_inlay_hints_method_call_skips_self(client):
    source = (
        "struct P { v: u8 }\n"
        "impl P {\n"
        "    fn bump(self, by: u8) -> u8 { self.v + by }\n"
        "}\n"
        "fn main(p: P) -> u8 { p.bump(7) }\n"
    )
    uri = client.open("ih3.rt", source)
    hints = client.result(
        "textDocument/inlayHint", {"textDocument": {"uri": uri}}
    )
    assert [h["label"] for h in hints] == ["by: "]
    assert hints[0]["position"] == _pos(source, "7)")


def test_inlay_hints_respect_requested_range(client):
    source = (
        "fn add(first: u32, second: u32) -> u32 { first + second }\n"
        "fn main() -> u32 {\n"
        "    add(\n"
        "        1,\n"
        "        2\n"
        "    )\n"
        "}\n"
    )
    uri = client.open("ih4.rt", source)
    line2 = _pos(source, "    )")["line"]
    hints = client.result(
        "textDocument/inlayHint",
        {
            "textDocument": {"uri": uri},
            "range": {
                "start": {"line": line2 - 1, "character": 0},
                "end": {"line": line2, "character": 0},
            },
        },
    )
    assert [h["label"] for h in hints] == ["second: "]


def test_implementation_returns_trait_impls(client):
    source = (
        "trait Show { fn show(self) -> u8 }\n"
        "struct P {}\n"
        "impl Show for P {\n"
        "    fn show(self) -> u8 { 1 }\n"
        "}\n"
    )
    uri = client.open("impl.rt", source)
    position = _pos(source, "Show {")
    result = client.result("textDocument/implementation", client.td(uri, position))
    assert result
    lines = {entry["range"]["start"]["line"] for entry in result}
    assert _pos(source, "impl Show")["line"] in lines
    # unknown trait name yields no implementations
    source2 = "fn nothing() -> u8 { 1 }\n"
    uri2 = client.open("impl2.rt", source2)
    assert (
        client.result("textDocument/implementation", client.td(uri2, _pos(source2, "nothing")))
        == []
    )


def test_type_definition_for_local_variable_and_type_use(client):
    source = (
        "struct Pair { a: u8 }\n"
        "fn f(p: Pair) -> u8 { p.a }\n"
    )
    uri = client.open("td.rt", source)
    local_pos = _pos(source, "p.a")
    via_local = client.result("textDocument/typeDefinition", client.td(uri, local_pos))
    assert via_local
    assert via_local[0]["range"]["start"]["line"] == _pos(source, "struct Pair")["line"]
    type_pos = _pos(source, "Pair) ->")
    via_type = client.result("textDocument/typeDefinition", client.td(uri, type_pos))
    assert via_type
    assert via_type[0]["range"]["start"]["line"] == _pos(source, "struct Pair")["line"]


def test_document_links_for_mod_and_use(tmp_path):
    main_source = "mod helpers;\nuse helpers::run;\nfn main() -> u8 { run() }\n"
    client = _Client(
        tmp_path,
        {
            "main.rt": main_source,
            "helpers.rt": "pub fn run() -> u8 { 1 }\n",
        },
    )
    uri = client.open("main.rt", main_source)
    links = client.result("textDocument/documentLink", {"textDocument": {"uri": uri}})
    assert len(links) == 2
    assert all(link["target"].endswith("helpers.rt") for link in links)
    lines = sorted(link["range"]["start"]["line"] for link in links)
    assert lines == [0, 1]


def test_document_links_skip_inline_mod_and_missing_files(client):
    source = "mod inline { }\nmod missing;\nfn f() -> u8 { 1 }\n"
    uri = client.open("links.rt", source)
    links = client.result("textDocument/documentLink", {"textDocument": {"uri": uri}})
    assert links == []


def test_folding_range_includes_use_list(client):
    source = (
        "use helpers::{\n"
        "    alpha,\n"
        "    beta,\n"
        "};\n"
        "fn f() -> u8 { 1 }\n"
    )
    uri = client.open("fold.rt", source)
    ranges = client.result("textDocument/foldingRange", {"textDocument": {"uri": uri}})
    assert any(r["startLine"] == 0 and r["endLine"] == 3 for r in ranges)
