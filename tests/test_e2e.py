"""End-to-end tests: LSP handshake and features over real stdio pipes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from rattle_lsp.protocol import make_notification, read_message, write_message

ROOT = Path(__file__).resolve().parent.parent

LIB = "pub fn shared(a: u8) -> u8 {\n    a + 1\n}\n"
MAIN = "fn main() -> u8 {\n    let x = shared(1);\n    x\n}\n"
BAD = "fn main( {\n"


def _env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    return env


class LspProcess:
    def __init__(self, root_uri: str):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "rattle_lsp", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_env(),
            cwd=str(ROOT),
        )
        self._id = 0
        self.notifications: List[Dict[str, Any]] = []
        self.request(
            "initialize",
            {"processId": None, "rootUri": root_uri, "capabilities": {}},
        )
        self.notify("initialized", {})

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        write_message(self.proc.stdin, make_notification(method, params))

    def request(self, method: str, params: Dict[str, Any]) -> Any:
        self._id += 1
        req_id = self._id
        write_message(
            self.proc.stdin,
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
        )
        while True:
            message = read_message(self.proc.stdout)
            assert message is not None, "server closed stdout before responding"
            if message.get("method") and "id" not in message:
                self.notifications.append(message)
                continue
            if message.get("id") == req_id:
                return message
            # response to something else or stray message: keep scanning
            self.notifications.append(message)

    def close(self) -> int:
        shutdown = self.request("shutdown", {})
        assert shutdown.get("result") is None
        self.notify("exit", {})
        try:
            return self.proc.wait(timeout=10)
        finally:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass


def _position_of(text: str, needle: str) -> Dict[str, int]:
    index = text.index(needle)
    line = text[:index].count("\n")
    line_start = text.rfind("\n", 0, index) + 1
    return {"line": line, "character": index - line_start}


def test_cli_version():
    result = subprocess.run(
        [sys.executable, "-m", "rattle_lsp", "--version"],
        capture_output=True,
        text=True,
        env=_env(),
        cwd=str(ROOT),
        timeout=30,
    )
    assert result.returncode == 0
    expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert result.stdout.strip() == expected


def test_lsp_end_to_end(tmp_path):
    lib_path = tmp_path / "lib.rt"
    main_path = tmp_path / "main.rt"
    lib_path.write_text(LIB, encoding="utf-8")
    main_path.write_text(MAIN, encoding="utf-8")
    main_uri = main_path.as_uri()
    lib_uri = lib_path.as_uri()

    client = LspProcess(tmp_path.as_uri())
    try:
        client.notify(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": main_uri,
                    "languageId": "rattle",
                    "version": 1,
                    "text": MAIN,
                }
            },
        )

        # documentSymbol
        symbols = client.request(
            "textDocument/documentSymbol", {"textDocument": {"uri": main_uri}}
        )
        assert [s["name"] for s in symbols["result"]] == ["main"]

        # definition across files
        definition = client.request(
            "textDocument/definition",
            {
                "textDocument": {"uri": main_uri},
                "position": _position_of(MAIN, "shared"),
            },
        )
        assert definition["result"], definition
        assert definition["result"][0]["uri"] == lib_uri
        assert definition["result"][0]["range"]["start"]["line"] == 0

        # hover
        hover = client.request(
            "textDocument/hover",
            {
                "textDocument": {"uri": main_uri},
                "position": _position_of(MAIN, "shared"),
            },
        )
        assert "pub fn shared" in hover["result"]["contents"]["value"]

        # rename across both files
        rename = client.request(
            "textDocument/rename",
            {
                "textDocument": {"uri": main_uri},
                "position": _position_of(MAIN, "shared"),
                "newName": "renamed",
            },
        )
        changes = rename["result"]["changes"]
        assert set(changes) == {main_uri, lib_uri}
        assert all(
            edit["newText"] == "renamed"
            for edits in changes.values()
            for edit in edits
        )

        # valid document produced an empty publishDiagnostics
        publish = [
            m
            for m in client.notifications
            if m.get("method") == "textDocument/publishDiagnostics"
            and m["params"]["uri"] == main_uri
        ]
        assert publish and publish[-1]["params"]["diagnostics"] == []

        # broken document -> diagnostics via push and pull
        bad_path = tmp_path / "bad.rt"
        bad_path.write_text(BAD, encoding="utf-8")
        bad_uri = bad_path.as_uri()
        client.notify(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": bad_uri,
                    "languageId": "rattle",
                    "version": 1,
                    "text": BAD,
                }
            },
        )
        pull = client.request(
            "textDocument/diagnostic", {"textDocument": {"uri": bad_uri}}
        )
        assert pull["result"]["items"], pull
        publish_bad = [
            m
            for m in client.notifications
            if m.get("method") == "textDocument/publishDiagnostics"
            and m["params"]["uri"] == bad_uri
        ]
        assert publish_bad and publish_bad[-1]["params"]["diagnostics"]

        # didChange fixes the document
        client.notify(
            "textDocument/didChange",
            {
                "textDocument": {"uri": bad_uri, "version": 2},
                "contentChanges": [{"text": "fn fixed() {}\n"}],
            },
        )
        fixed = client.request(
            "textDocument/documentSymbol", {"textDocument": {"uri": bad_uri}}
        )
        assert [s["name"] for s in fixed["result"]] == ["fixed"]
        publish_fixed = [
            m
            for m in client.notifications
            if m.get("method") == "textDocument/publishDiagnostics"
            and m["params"]["uri"] == bad_uri
        ]
        assert publish_fixed[-1]["params"]["diagnostics"] == []

        # semantic tokens full request
        tokens = client.request(
            "textDocument/semanticTokens/full",
            {"textDocument": {"uri": main_uri}},
        )
        assert tokens["result"]["data"]
        assert len(tokens["result"]["data"]) % 5 == 0
    finally:
        code = client.close()
    assert code == 0
