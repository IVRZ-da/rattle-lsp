"""Minimal LSP/JSON-RPC 2.0 transport over binary streams (Content-Length framing)."""

from __future__ import annotations

import json
from typing import Any, BinaryIO, Dict, Optional


ERROR_INVALID_REQUEST = -32600
ERROR_METHOD_NOT_FOUND = -32601
ERROR_INVALID_PARAMS = -32602
ERROR_INTERNAL_ERROR = -32603
ERROR_SERVER_NOT_INITIALIZED = -32002
ERROR_REQUEST_CANCELLED = -32800


class ProtocolError(Exception):
    """Malformed LSP frame (bad header, bad length, unreadable JSON)."""


class RpcError(Exception):
    """A JSON-RPC error that should be returned to the client as-is."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def read_message(stream: BinaryIO) -> Optional[Dict[str, Any]]:
    """Read one framed JSON-RPC message. Returns None on EOF."""
    while True:
        headers: Dict[str, str] = {}
        while True:
            line = stream.readline()
            if not line:
                return None
            if line in (b"\r\n", b"\n"):
                break
            try:
                text = line.decode("ascii").strip()
            except UnicodeDecodeError as exc:
                raise ProtocolError(f"non-ascii header: {line!r}") from exc
            if ":" not in text:
                raise ProtocolError(f"malformed header line: {text!r}")
            name, value = text.split(":", 1)
            headers[name.strip().lower()] = value.strip()
        if not headers:
            # stray blank line between messages — skip it
            continue
        break

    raw_length = headers.get("content-length")
    if raw_length is None or not raw_length.isdigit():
        raise ProtocolError(f"missing/invalid Content-Length: {raw_length!r}")
    length = int(raw_length)
    body = b""
    while len(body) < length:
        chunk = stream.read(length - len(body))
        if not chunk:
            return None
        body += chunk
    try:
        message = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"invalid JSON body: {exc}") from exc
    if not isinstance(message, dict):
        raise ProtocolError("JSON-RPC message must be an object")
    return message


def write_message(stream: BinaryIO, payload: Dict[str, Any]) -> None:
    """Write one framed JSON-RPC message."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    stream.write(header)
    stream.write(body)
    stream.flush()


def make_response(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def make_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def make_notification(method: str, params: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}
