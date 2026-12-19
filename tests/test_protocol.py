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
