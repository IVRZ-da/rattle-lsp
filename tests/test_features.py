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
