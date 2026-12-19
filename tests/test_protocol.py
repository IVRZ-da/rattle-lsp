"""Framing and JSON-RPC helper tests."""

from __future__ import annotations

import io
import json

import pytest

from rattle_lsp.protocol import (
    ProtocolError,
    make_error,
    make_notification,
    make_response,
    read_message,
    write_message,
)


def test_write_then_read_roundtrip():
    buf = io.BytesIO()
    write_message(buf, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    buf.seek(0)
    assert read_message(buf) == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {},
    }


def test_multiple_messages_in_stream():
    buf = io.BytesIO()
    write_message(buf, {"id": 1, "result": None})
    write_message(buf, {"id": 2, "result": [1, 2, 3]})
    buf.seek(0)
    assert read_message(buf) == {"id": 1, "result": None}
    assert read_message(buf) == {"id": 2, "result": [1, 2, 3]}
    assert read_message(buf) is None


def test_eof_returns_none():
    assert read_message(io.BytesIO(b"")) is None


def test_unicode_body_uses_byte_length():
    buf = io.BytesIO()
    payload = {"text": "größe ≡ 0 🚀"}
    write_message(buf, payload)
    framed = buf.getvalue()
    header, body = framed.split(b"\r\n\r\n", 1)
    assert header.startswith(b"Content-Length: ")
    assert int(header.split(b":")[1]) == len(body)
    buf.seek(0)
    assert read_message(buf) == payload


def test_blank_lines_between_messages_are_skipped():
    body = json.dumps({"id": 9}).encode()
    raw = b"\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
    assert read_message(io.BytesIO(raw)) == {"id": 9}


def test_missing_content_length_raises():
    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b"Content-Type: x\r\n\r\n{}"))


def test_non_numeric_content_length_raises():
    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b"Content-Length: kaputt\r\n\r\n{}"))


def test_bad_header_line_raises():
    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b"no colon here\r\n\r\n{}"))


def test_invalid_json_body_raises():
    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b"Content-Length: 3\r\n\r\n{xx"))


def test_helpers_shape():
    assert make_response(7, {"ok": True}) == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {"ok": True},
    }
    err = make_error(7, -32601, "nope", {"detail": 1})
    assert err["error"] == {"code": -32601, "message": "nope", "data": {"detail": 1}}
    assert make_notification("exit", None) == {
        "jsonrpc": "2.0",
        "method": "exit",
        "params": None,
    }


# ---------------------------------------------------------------------------
# incremental document sync (rs6)
# ---------------------------------------------------------------------------
def _lsp_server(tmp_path):
    from rattle_lsp.server import Server

    server = Server(io.BytesIO())
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"rootUri": tmp_path.as_uri()},
        }
    )
    assert response["result"]["capabilities"]["textDocumentSync"]["change"] == 2
    return server


def _open_doc(server, path, text):
    server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {
                "textDocument": {
                    "uri": path.as_uri(),
                    "languageId": "rattle",
                    "version": 1,
                    "text": text,
                }
            },
        }
    )


def _change_doc(server, path, changes, version=2):
    server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": path.as_uri(), "version": version},
                "contentChanges": changes,
            },
        }
    )


def _spy_parse(monkeypatch):
    import rattle_lsp.server as server_mod

    calls = []
    original = server_mod.parse_bytes

    def spy(source, old_tree=None):
        calls.append(old_tree)
        return original(source, old_tree=old_tree)

    monkeypatch.setattr(server_mod, "parse_bytes", spy)
    return calls


def test_incremental_did_change_reuses_edited_tree(tmp_path, monkeypatch):
    path = tmp_path / "a.rt"
    source = "fn a() -> u8 { 1 }\n"
    server = _lsp_server(tmp_path)
    _open_doc(server, path, source)
    calls = _spy_parse(monkeypatch)
    char = source.index("1")
    _change_doc(
        server,
        path,
        [
            {
                "range": {
                    "start": {"line": 0, "character": char},
                    "end": {"line": 0, "character": char + 1},
                },
                "text": "9",
            }
        ],
    )
    assert len(calls) == 1 and calls[0] is not None
    assert server.index.docs[str(path)].text == "fn a() -> u8 { 9 }\n"
    assert server.index.document_symbols(str(path))[0]["name"] == "a"


def test_multiple_ranges_in_one_change_shift_positions(tmp_path, monkeypatch):
    path = tmp_path / "b.rt"
    source = "fn a() -> u8 { 1 }\n"
    server = _lsp_server(tmp_path)
    _open_doc(server, path, source)
    calls = _spy_parse(monkeypatch)
    a_pos = source.index("a")
    one_pos = source.index("1")
    _change_doc(
        server,
        path,
        [
            {
                "range": {
                    "start": {"line": 0, "character": a_pos},
                    "end": {"line": 0, "character": a_pos + 1},
                },
                "text": "ab",
            },
            {
                "range": {
                    "start": {"line": 0, "character": one_pos + 1},
                    "end": {"line": 0, "character": one_pos + 2},
                },
                "text": "2",
            },
        ],
    )
    assert len(calls) == 1 and calls[0] is not None
    assert server.index.docs[str(path)].text == "fn ab() -> u8 { 2 }\n"
    names = [d.name for d in server.index.file_defs[str(path)]]
    assert "ab" in names


def test_full_change_does_not_reuse_tree(tmp_path, monkeypatch):
    path = tmp_path / "c.rt"
    server = _lsp_server(tmp_path)
    _open_doc(server, path, "fn a() -> u8 { 1 }\n")
    calls = _spy_parse(monkeypatch)
    _change_doc(
        server,
        path,
        [{"text": "fn c() -> u8 { 3 }\n"}],
    )
    assert len(calls) == 1 and calls[0] is None
    assert server.index.docs[str(path)].text == "fn c() -> u8 { 3 }\n"
    assert "c" in [d.name for d in server.index.file_defs[str(path)]]


def test_incremental_change_uses_utf16_columns(tmp_path, monkeypatch):
    path = tmp_path / "emoji.rt"
    source = 'fn f() -> u8 { let s = "🚀"; 1 }\n'
    server = _lsp_server(tmp_path)
    _open_doc(server, path, source)
    calls = _spy_parse(monkeypatch)
    char_index = source.index("1 }")
    utf16_char = len(source[:char_index].encode("utf-16-le")) // 2
    _change_doc(
        server,
        path,
        [
            {
                "range": {
                    "start": {"line": 0, "character": utf16_char},
                    "end": {"line": 0, "character": utf16_char + 1},
                },
                "text": "2",
            }
        ],
    )
    assert calls and calls[-1] is not None
    assert server.index.docs[str(path)].text == 'fn f() -> u8 { let s = "🚀"; 2 }\n'


# ---------------------------------------------------------------------------
# protocol hygiene: exit codes, shutdown guard, cancel, logging (rs12)
# ---------------------------------------------------------------------------
def _run_stdio(messages):
    import os
    import subprocess
    import sys
    from pathlib import Path

    buf = io.BytesIO()
    for message in messages:
        write_message(buf, message)
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    return subprocess.run(
        [sys.executable, "-m", "rattle_lsp", "--stdio"],
        input=buf.getvalue(),
        capture_output=True,
        env=env,
        cwd=str(root),
        timeout=20,
    )


def _init_msg():
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


def test_exit_without_shutdown_returns_exit_code_1():
    proc = _run_stdio([_init_msg(), {"jsonrpc": "2.0", "method": "exit"}])
    assert proc.returncode == 1


def test_shutdown_then_exit_returns_exit_code_0():
    proc = _run_stdio(
        [
            _init_msg(),
            {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None},
            {"jsonrpc": "2.0", "method": "exit"},
        ]
    )
    assert proc.returncode == 0


def test_shutdown_guard_rejects_requests_and_ignores_notifications():
    from rattle_lsp.server import Server

    out = io.BytesIO()
    server = Server(out)
    server.handle(_init_msg())
    shutdown = server.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": {}}
    )
    assert shutdown["result"] is None
    late = server.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "textDocument/hover", "params": {}}
    )
    assert late["error"]["code"] == -32600
    assert not server.exit_requested
    # notifications after shutdown (other than exit) are dropped silently
    server.handle(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": "file:///x.rt", "text": "fn f() {}"}},
        }
    )
    assert server.index.docs == {}
    server.handle({"jsonrpc": "2.0", "method": "exit"})
    assert server.exit_requested is True


def test_cancel_request_notification_aborts_matching_request():
    from rattle_lsp.server import Server

    server = Server(io.BytesIO())
    server.handle(_init_msg())
    server.handle(
        {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 42}}
    )
    cancelled = server.handle(
        {"jsonrpc": "2.0", "id": 42, "method": "shutdown", "params": {}}
    )
    assert cancelled["error"]["code"] == -32800
    assert cancelled["error"]["message"] == "RequestCancelled"
    # the cancelled id is consumed; another id still works
    okay = server.handle(
        {"jsonrpc": "2.0", "id": 43, "method": "shutdown", "params": {}}
    )
    assert okay["result"] is None


def test_cli_logging_goes_to_stderr():
    import sys

    from rattle_lsp import cli

    logger = cli.setup_logging("DEBUG")
    assert logger.name == "rattle_lsp"
    logger_level = 10
    assert logger.level == logger_level
    assert logger.propagate is False
    assert len(logger.handlers) == 1
    assert logger.handlers[0].stream is sys.stderr
    args = cli.build_parser().parse_args([])
    assert args.log_level == "WARNING"
    args_debug = cli.build_parser().parse_args(["--log-level", "DEBUG"])
    assert args_debug.log_level == "DEBUG"
    cli.setup_logging("WARNING")
