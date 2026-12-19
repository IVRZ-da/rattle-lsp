"""Core tests: positions, parsing, symbols, diagnostics, index, server lifecycle."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from rattle_lsp import symbols as sym
from rattle_lsp.diagnostics import collect_syntax_diagnostics
from rattle_lsp.index import WorkspaceIndex
from rattle_lsp.parser import parse_bytes
from rattle_lsp.protocol import make_notification, make_response, read_message, write_message
from rattle_lsp.server import Server
from rattle_lsp.text import Document

SOURCE = """#![dialect(Rust)]

pub struct Even {
    n: u8,
    ghost even: { n % 2 ≡ 0 },
}

pub fn max(x: u8, y: u8) -> u8
    requires { x > 0 }
    ensures { result ≡ specs.larger x y }
{
    if x < y { y } else { x }
}

pub fn double(x: u8) -> u8 {
    x + x
}
"""


# --------------------------------------------------------------------------
# text / Document
# --------------------------------------------------------------------------
def test_ascii_positions():
    doc = Document("abc\ndef\n")
    assert doc.byte_to_position(0) == {"line": 0, "character": 0}
    assert doc.byte_to_position(4) == {"line": 1, "character": 0}
    assert doc.position_to_byte(1, 2) == 6
    assert doc.range_from_bytes(4, 7) == {
        "start": {"line": 1, "character": 0},
        "end": {"line": 1, "character": 3},
    }


def test_utf16_positions_with_non_ascii():
    doc = Document("größe\n🚀x\n")
    # 'größe' = 5 chars, ö/ß are 2 bytes each; LSP character counts UTF-16 units
    assert doc.position_to_byte(0, 5) == len("größe".encode())
    line2 = "🚀x"  # rocket is 1 code point, 2 UTF-16 units, 4 bytes
    assert doc.position_to_byte(1, 2) == len("größe\n".encode()) + 4
    pos = doc.byte_to_position(len("größe\n".encode()) + 4)
    assert pos == {"line": 1, "character": 2}


def test_word_at():
    doc = Document("fn main() { let value = 1; }\n")
    word = doc.word_at(0, 4)
    assert word is not None
    assert word["name"] == "main"
    assert doc.text[word["start_byte"] : word["end_byte"]] == "main"
    assert doc.word_at(0, 20)["name"] == "value"
    assert doc.word_at(0, 8) is None  # ')' is not an identifier character


# --------------------------------------------------------------------------
# parser, symbols, diagnostics
# --------------------------------------------------------------------------
def _parse(text: str):
    doc = Document(text, "/tmp/x.rt")
    tree = parse_bytes(doc.source_bytes)
    return doc, tree


def test_parse_fixture_has_no_syntax_errors():
    doc, tree = _parse(SOURCE)
    assert collect_syntax_diagnostics(doc, tree.root_node) == []


def test_extract_definitions():
    doc, tree = _parse(SOURCE)
    top, flat = sym.extract_definitions(doc, tree.root_node)
    names = [d.name for d in top]
    assert names == ["Even", "max", "double"]

    even = top[0]
    assert even.kind == sym.STRUCT
    assert [c.name for c in even.children] == ["n", "even"]
    assert even.children[0].kind == sym.FIELD

    maxfn = top[1]
    assert maxfn.kind == sym.FUNCTION
    assert "requires" in maxfn.signature and "u8" in maxfn.signature
    assert maxfn.signature.rstrip().endswith("}")
    # signature excludes the body
    assert "x + x" not in maxfn.signature
    assert top[2].signature.startswith("pub fn double")

    flat_names = [d.name for d in flat]
    assert {"Even", "n", "even", "max", "double"} <= set(flat_names)


def test_impl_methods_are_marked_as_methods():
    src = "struct S { v: u8 }\nimpl S {\n    fn get(&self) -> u8 { self.v }\n}\n"
    doc, tree = _parse(src)
    top, _ = sym.extract_definitions(doc, tree.root_node)
    impl = [d for d in top if d.kind_name == "impl"][0]
    assert [c.name for c in impl.children] == ["get"]
    assert impl.children[0].kind == sym.METHOD


def test_doc_comments_are_attached():
    src = "/// Adds two numbers.\nfn add(a: u8, b: u8) -> u8 { a + b }\n"
    doc, tree = _parse(src)
    top, _ = sym.extract_definitions(doc, tree.root_node)
    assert "Adds two numbers." in top[0].doc


def test_syntax_diagnostics_report_errors():
    doc, tree = _parse("fn main( {\n")
    diags = collect_syntax_diagnostics(doc, tree.root_node)
    assert diags
    assert all(d["severity"] == 1 and d["source"] == "rattle-lsp" for d in diags)
    assert any("syntax error" in d["message"] for d in diags)


def test_is_code_position_excludes_comments_and_antt():
    doc, tree = _parse(SOURCE)
    root = tree.root_node
    pos = SOURCE.index("n % 2") + 2  # inside the AnTT contract body
    assert not sym.is_code_position(root, pos, pos + 1)
    pos_comment = 3  # inside the #![dialect...] attribute? not a comment; pick '// x'
    doc2, tree2 = _parse("// fn hidden() {}\nfn shown() {}\n")
    idx = doc2.text.index("hidden")
    assert not sym.is_code_position(tree2.root_node, idx, idx + 6)


# --------------------------------------------------------------------------
# workspace index
# --------------------------------------------------------------------------
def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def test_workspace_index_symbols_and_occurrences(tmp_path):
    _write(tmp_path / "a.rt", "pub fn helper() -> u8 { 1 }\n")
    _write(tmp_path / "b.rt", "fn caller() -> u8 {\n    helper()\n}\n")
    index = WorkspaceIndex()
    index.set_roots([str(tmp_path)])
    index.ensure_scanned()

    defs = index.definitions_for("helper")
    assert [d.file for d in defs] == [str(tmp_path / "a.rt")]
    assert index.workspace_symbols("help")[0].name == "helper"
    assert index.workspace_symbols("zzz") == []

    occurrences = index.find_occurrences("helper")
    assert {path for path, _ in occurrences} == {
        str(tmp_path / "a.rt"),
        str(tmp_path / "b.rt"),
    }
    only_refs = index.find_occurrences("helper", include_declaration=False)
    assert [path for path, _ in only_refs] == [str(tmp_path / "b.rt")]

    syms_a = index.document_symbols(str(tmp_path / "a.rt"))
    assert syms_a[0]["name"] == "helper"


# --------------------------------------------------------------------------
# server lifecycle
# --------------------------------------------------------------------------
def _drain_messages(buf: io.BytesIO) -> list:
    buf.seek(0)
    messages = []
    while True:
        msg = read_message(buf)
        if msg is None:
            break
        messages.append(msg)
    buf.seek(0)
    buf.truncate(0)
    return messages


def test_server_initialize_and_capabilities():
    out = io.BytesIO()
    server = Server(out)
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": Path("/tmp").as_uri()},
        }
    )
    assert response["id"] == 1
    caps = response["result"]["capabilities"]
    assert caps["positionEncoding"] == "utf-16"
    assert caps["definitionProvider"] is True
    assert caps["textDocumentSync"]["change"] == 2
    assert response["result"]["serverInfo"]["name"] == "rattle-lsp"
    assert server.initialized is True
    # shutdown handshake
    shutdown = server.handle({"jsonrpc": "2.0", "id": 2, "method": "shutdown"})
    assert shutdown["result"] is None
    assert server.shutdown_requested is True
    server.handle({"jsonrpc": "2.0", "method": "exit"})
    assert server.exit_requested is True


def test_server_didopen_publishes_diagnostics_and_symbols(tmp_path):
    bad = "fn main( {\n"
    path = tmp_path / "bad.rt"
    _write(path, bad)
    uri = path.as_uri()

    out = io.BytesIO()
    server = Server(out)
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {
                "textDocument": {
                    "uri": uri,
                    "languageId": "rattle",
                    "version": 1,
                    "text": bad,
                }
            },
        }
    )
    messages = _drain_messages(out)
    publish = [m for m in messages if m.get("method") == "textDocument/publishDiagnostics"]
    assert len(publish) == 1
    assert publish[0]["params"]["uri"] == uri
    assert publish[0]["params"]["diagnostics"]

    pull = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "textDocument/diagnostic",
            "params": {"textDocument": {"uri": uri}},
        }
    )
    assert pull["result"]["kind"] == "full"
    assert pull["result"]["items"]

    # didChange to valid source clears diagnostics
    server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": SOURCE}],
            },
        }
    )
    messages = _drain_messages(out)
    publish = [m for m in messages if m.get("method") == "textDocument/publishDiagnostics"]
    assert publish[-1]["params"]["diagnostics"] == []

    symbols = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "textDocument/documentSymbol",
            "params": {"textDocument": {"uri": uri}},
        }
    )
    names = [s["name"] for s in symbols["result"]]
    assert names == ["Even", "max", "double"]

    ws = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "workspace/symbol",
            "params": {"query": "dou"},
        }
    )
    assert [s["name"] for s in ws["result"]] == ["double"]
    assert ws["result"][0]["location"]["uri"].endswith("bad.rt")


def test_unknown_method_returns_method_not_found():
    server = Server(io.BytesIO())
    response = server.handle(
        {"jsonrpc": "2.0", "id": 5, "method": "textDocument/doesNotExist", "params": {}}
    )
    assert response["error"]["code"] == -32601


# --------------------------------------------------------------------------
# disk tree cache (rs4)
# --------------------------------------------------------------------------
def test_document_and_tree_cache_hit(tmp_path, monkeypatch):
    import rattle_lsp.index as index_mod

    path = str(tmp_path / "a.rt")
    _write(tmp_path / "a.rt", "fn a() -> u8 { 1 }\n")
    calls = {"n": 0}
    original = index_mod.parse_bytes

    def counting(data):
        calls["n"] += 1
        return original(data)

    monkeypatch.setattr(index_mod, "parse_bytes", counting)
    index = WorkspaceIndex()
    doc1, tree1 = index.document_and_tree(path)
    doc2, tree2 = index.document_and_tree(path)
    assert calls["n"] == 1
    assert tree1 is tree2 and doc1 is doc2


def test_document_and_tree_invalidated_by_mtime_and_size(tmp_path, monkeypatch):
    import rattle_lsp.index as index_mod

    path = str(tmp_path / "a.rt")
    _write(tmp_path / "a.rt", "fn a() -> u8 { 1 }\n")
    calls = {"n": 0}
    original = index_mod.parse_bytes

    def counting(data):
        calls["n"] += 1
        return original(data)

    monkeypatch.setattr(index_mod, "parse_bytes", counting)
    index = WorkspaceIndex()
    doc1, tree1 = index.document_and_tree(path)
    # same size but newer mtime -> must reparse
    _write(tmp_path / "a.rt", "fn b() -> u8 { 2 }\n")
    import os as _os

    stat = _os.stat(path)
    _os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    doc2, tree2 = index.document_and_tree(path)
    assert calls["n"] == 2
    assert doc2.text.startswith("fn b") and tree2 is not tree1
    # another call is a hit again
    _, tree3 = index.document_and_tree(path)
    assert calls["n"] == 2 and tree3 is tree2
    assert doc1 is not doc2


def test_close_document_drops_disk_cache(tmp_path):
    path = str(tmp_path / "a.rt")
    _write(tmp_path / "a.rt", "fn a() -> u8 { 1 }\n")
    index = WorkspaceIndex()
    index.open_document(path, "fn edited() -> u8 { 9 }\n")
    index.close_document(path)
    _write(tmp_path / "a.rt", "fn from_disk() -> u8 { 2 }\n")
    pair = index.document_and_tree(path)
    assert pair is not None and "from_disk" in pair[0].text


def test_find_occurrences_reuses_disk_cache(tmp_path, monkeypatch):
    import rattle_lsp.index as index_mod

    _write(tmp_path / "a.rt", "pub fn helper() -> u8 { 1 }\n")
    _write(tmp_path / "b.rt", "fn caller() -> u8 { helper() }\n")
    calls = {"n": 0}
    original = index_mod.parse_bytes

    def counting(data):
        calls["n"] += 1
        return original(data)

    monkeypatch.setattr(index_mod, "parse_bytes", counting)
    index = WorkspaceIndex()
    index.set_roots([str(tmp_path)])
    first = index.find_occurrences("helper")
    assert len(first) == 2
    assert calls["n"] == 2  # scan parsed each file once (cache filled)
    second = index.find_occurrences("helper")
    assert second == first
    assert calls["n"] == 2  # no reparsing on the second call
    # a changed file is picked up on the next call
    _write(tmp_path / "b.rt", "fn caller() -> u8 { helper() + helper() }\n")
    third = index.find_occurrences("helper")
    assert len(third) == 3
    assert calls["n"] == 3


# --------------------------------------------------------------------------
# index refresh on didSave / watched files / didChange before didOpen (rs5)
# --------------------------------------------------------------------------
def _notify(server, method, params):
    server.handle({"jsonrpc": "2.0", "method": method, "params": params})


def test_did_save_refreshes_index(tmp_path):
    path = tmp_path / "a.rt"
    _write(path, "fn one() -> u8 { 1 }\n")
    server = Server(io.BytesIO())
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    uri = path.as_uri()
    _notify(
        server,
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "languageId": "rattle", "version": 1, "text": path.read_text()}},
    )
    assert server.index.workspace_symbols("one")
    new_text = "fn two() -> u8 { 2 }\n"
    _write(path, new_text)
    _notify(
        server,
        "textDocument/didChange",
        {"textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": new_text}]},
    )
    _notify(server, "textDocument/didSave", {"textDocument": {"uri": uri}})
    assert server.index.workspace_symbols("two")
    assert server.index.workspace_symbols("one") == []


def test_did_save_with_text_updates_definitions(tmp_path):
    path = tmp_path / "a.rt"
    _write(path, "fn one() -> u8 { 1 }\n")
    server = Server(io.BytesIO())
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    uri = path.as_uri()
    new_text = "fn fresh() -> u8 { 2 }\n"
    _notify(
        server,
        "textDocument/didSave",
        {"textDocument": {"uri": uri}, "text": new_text},
    )
    assert server.index.workspace_symbols("fresh")
    assert server.index.workspace_symbols("one") == []


def test_watched_file_change_refreshes_index(tmp_path):
    path = tmp_path / "a.rt"
    _write(path, "fn old() -> u8 { 1 }\n")
    server = Server(io.BytesIO())
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    assert server.index.workspace_symbols("old")
    _write(path, "fn fresh() -> u8 { 2 }\n")
    _notify(
        server,
        "workspace/didChangeWatchedFiles",
        {"changes": [{"uri": path.as_uri(), "type": 2}]},
    )
    assert server.index.workspace_symbols("fresh")
    assert server.index.workspace_symbols("old") == []
    path.unlink()
    _notify(
        server,
        "workspace/didChangeWatchedFiles",
        {"changes": [{"uri": path.as_uri(), "type": 3}]},
    )
    assert server.index.workspace_symbols("fresh") == []


def test_did_change_before_did_open_uses_disk_text(tmp_path):
    path = tmp_path / "a.rt"
    _write(path, "fn a() -> u8 { 1 }\n")
    server = Server(io.BytesIO())
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    uri = path.as_uri()
    new_text = "fn b() -> u8 { 2 }\n"
    _notify(
        server,
        "textDocument/didChange",
        {"textDocument": {"uri": uri, "version": 2}, "contentChanges": [{"text": new_text}]},
    )
    assert server.index.workspace_symbols("b")
    assert server.index.workspace_symbols("a") == []
    # incremental range edit on the document opened by didChange
    char = new_text.index("2")
    _notify(
        server,
        "textDocument/didChange",
        {
            "textDocument": {"uri": uri, "version": 3},
            "contentChanges": [
                {
                    "range": {
                        "start": {"line": 0, "character": char},
                        "end": {"line": 0, "character": char + 1},
                    },
                    "text": "3",
                }
            ],
        },
    )
    assert server.index.docs[str(path)].text == "fn b() -> u8 { 3 }\n"
