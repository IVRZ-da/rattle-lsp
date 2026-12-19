"""LSP server core: lifecycle, document sync and request dispatch."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from . import __version__
from . import symbols as sym
from .diagnostics import collect_syntax_diagnostics
from .index import WorkspaceIndex
from .parser import parse_bytes
from .protocol import (
    ERROR_INVALID_REQUEST,
    ERROR_REQUEST_CANCELLED,
    ProtocolError,
    RpcError,
    make_error,
    make_notification,
    make_response,
    read_message,
    write_message,
)
from .text import Document

logger = logging.getLogger("rattle_lsp")

TOKEN_TYPES = [
    "keyword",
    "comment",
    "string",
    "number",
    "function",
    "struct",
    "enum",
    "interface",
    "type",
    "variable",
    "parameter",
    "property",
    "macro",
    "namespace",
]
TOKEN_MODIFIERS = ["declaration"]


class Server:
    """Stateful LSP server. Feed it messages via :meth:`handle`."""

    def __init__(self, out_stream: Optional[BinaryIO] = None) -> None:
        self.index = WorkspaceIndex()
        self.initialized = False
        self.shutdown_requested = False
        self.exit_requested = False
        self._out = out_stream
        self._semantic_results: Dict[str, Tuple[str, List[int]]] = {}
        self._semantic_seq = 0
        self._cancelled_ids: Dict[Any, None] = {}

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def path_to_uri(path: str) -> str:
        return Path(path).resolve().as_uri()

    @staticmethod
    def uri_to_path(uri: str) -> str:
        parsed = urlparse(uri or "")
        if parsed.scheme and parsed.scheme != "file":
            return ""
        raw = unquote(parsed.path) if parsed.scheme else uri
        return raw

    def _publish_diagnostics(self, uri: str, diagnostics: List[Dict[str, Any]]) -> None:
        if self._out is None:
            return
        try:
            write_message(
                self._out,
                make_notification(
                    "textDocument/publishDiagnostics",
                    {"uri": uri, "diagnostics": diagnostics},
                ),
            )
        except OSError:  # pragma: no cover - broken pipe
            pass

    def _ensure_document(self, uri: str) -> Optional[str]:
        path = self.uri_to_path(uri)
        if not path:
            return None
        pair = self.index.document_and_tree(path)
        if pair is None:
            return None
        document, tree = pair
        if path not in self.index.file_defs:
            self.index.index_text(
                path, document.text, document=document, tree=tree
            )
        return path

    def _diagnostics_for(self, path: str) -> List[Dict[str, Any]]:
        pair = self.index.document_and_tree(path)
        if pair is None:
            return []
        document, tree = pair
        return collect_syntax_diagnostics(document, tree.root_node)

    # -- incoming messages -------------------------------------------------
    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = message.get("method")
        msg_id = message.get("id")
        if method is None:
            return None  # response to a server request (we send none)
        params = message.get("params") or {}
        if msg_id is None:
            self._handle_notification(method, params)
            return None
        if msg_id in self._cancelled_ids:
            self._cancelled_ids.pop(msg_id, None)
            return make_error(msg_id, ERROR_REQUEST_CANCELLED, "RequestCancelled")
        if self.shutdown_requested:
            return make_error(msg_id, ERROR_INVALID_REQUEST, "Server is shutting down")
        return self._handle_request(msg_id, method, params)

    def _handle_notification(self, method: str, params: Dict[str, Any]) -> None:
        try:
            if method == "$/cancelRequest":
                cancel_id = params.get("id")
                if cancel_id is not None:
                    self._cancelled_ids[cancel_id] = None
                    while len(self._cancelled_ids) > 256:
                        self._cancelled_ids.pop(next(iter(self._cancelled_ids)))
                return
            if method == "exit":
                self.exit_requested = True
                return
            if self.shutdown_requested:
                return  # ignore notifications after shutdown (except exit)
            if method == "textDocument/didOpen":
                item = params.get("textDocument") or {}
                uri = item.get("uri") or ""
                path = self.uri_to_path(uri)
                if path:
                    document, tree = self.index.open_document(
                        path, item.get("text") or ""
                    )
                    if not self.index.roots:
                        self.index.set_roots([str(Path(path).parent)])
                        # keep the freshly opened document cached after set_roots
                        self.index.docs[path] = document
                        self.index.trees[path] = tree
                    self._publish_diagnostics(
                        uri, collect_syntax_diagnostics(document, tree.root_node)
                    )
            elif method == "textDocument/didChange":
                item = params.get("textDocument") or {}
                uri = item.get("uri") or ""
                path = self.uri_to_path(uri)
                if path:
                    text, edited_tree = self._apply_changes(
                        path, params.get("contentChanges") or []
                    )
                    document = Document(text, path)
                    tree = parse_bytes(
                        document.source_bytes, old_tree=edited_tree
                    )
                    self.index.index_text(
                        path, text, document=document, tree=tree
                    )
                    self._publish_diagnostics(
                        uri, collect_syntax_diagnostics(document, tree.root_node)
                    )
            elif method == "textDocument/didSave":
                item = params.get("textDocument") or {}
                uri = item.get("uri") or ""
                path = self.uri_to_path(uri)
                if path:
                    text = params.get("text")
                    if text is None:
                        pair = self.index.document_and_tree(path)
                        text = pair[0].text if pair is not None else None
                    if text is not None:
                        self.index.index_text(path, text)
            elif method == "workspace/didChangeWatchedFiles":
                for change in params.get("changes") or []:
                    path = self.uri_to_path((change or {}).get("uri") or "")
                    if not path:
                        continue
                    file_type = (change or {}).get("type")
                    self.index.invalidate_path(path, deleted=file_type == 3)
            elif method == "textDocument/didClose":
                item = params.get("textDocument") or {}
                uri = item.get("uri") or ""
                path = self.uri_to_path(uri)
                if path:
                    self.index.close_document(path)
                self._publish_diagnostics(uri, [])
            # initialized, $/setTrace, workspace/didChangeConfiguration: ignore
        except Exception as exc:  # noqa: BLE001 - notifications must never crash
            logger.warning("notification %s failed: %s", method, exc)

    def _apply_changes(
        self, path: str, changes: List[Dict[str, Any]]
    ) -> Tuple[str, Any]:
        """Apply contentChanges in order; returns (text, edited old tree or None).

        Range changes are mirrored into ``tree.edit(...)`` so tree-sitter can
        reparse incrementally.  A full-text change disables that reuse.
        """
        pair = self.index.document_and_tree(path)
        text = pair[0].text if pair else ""
        tree = pair[1] if pair else None
        for change in changes:
            if "range" in change and change["range"]:
                document = Document(text, path)
                rng = change["range"]
                start = document.position_to_byte(
                    rng["start"]["line"], rng["start"]["character"]
                )
                end = document.position_to_byte(
                    rng["end"]["line"], rng["end"]["character"]
                )
                insert = change.get("text") or ""
                if tree is not None:
                    insert_bytes = insert.encode("utf-8")
                    start_point = self._byte_point(document, start)
                    old_end_point = self._byte_point(document, end)
                    parts = insert.split("\n")
                    if len(parts) > 1:
                        new_end_point = (
                            start_point[0] + len(parts) - 1,
                            len(parts[-1].encode("utf-8")),
                        )
                    else:
                        new_end_point = (
                            start_point[0],
                            start_point[1] + len(insert_bytes),
                        )
                    tree.edit(
                        start,
                        end,
                        start + len(insert_bytes),
                        start_point,
                        old_end_point,
                        new_end_point,
                    )
                chars_start = len(document.source_bytes[:start].decode("utf-8", "replace"))
                chars_end = len(document.source_bytes[:end].decode("utf-8", "replace"))
                text = text[:chars_start] + insert + text[chars_end:]
            else:
                text = change.get("text") or ""
                tree = None
        return text, tree

    @staticmethod
    def _byte_point(document: Document, byte_offset: int) -> Tuple[int, int]:
        """tree-sitter Point (row, byte column) for a byte offset."""
        line = document.byte_to_position(byte_offset)["line"]
        column = max(0, byte_offset - document.line_byte_start(line))
        return line, column

    def _handle_request(
        self, msg_id: Any, method: str, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        try:
            handler = self._REQUESTS.get(method)
            if handler is None:
                return make_error(msg_id, -32601, f"Method not found: {method}")
            return make_response(msg_id, handler(self, params))
        except RpcError as exc:
            return make_error(msg_id, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 - report, never crash the loop
            logger.warning("request %s failed: %s", method, exc)
            return make_error(msg_id, -32603, f"Internal error: {exc}")

    # -- request handlers --------------------------------------------------
    def _req_initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        roots: List[str] = []
        for folder in params.get("workspaceFolders") or []:
            p = self.uri_to_path((folder or {}).get("uri") or "")
            if p:
                roots.append(p)
        if not roots and params.get("rootUri"):
            p = self.uri_to_path(params["rootUri"])
            if p:
                roots.append(p)
        if not roots and params.get("rootPath"):
            roots.append(str(params["rootPath"]))
        self.index.set_roots(roots)
        self.initialized = True
        return {
            "capabilities": {
                "positionEncoding": "utf-16",
                "textDocumentSync": {
                    "openClose": True,
                    "change": 2,  # Incremental
                    "save": {"includeText": False},
                },
                "documentSymbolProvider": True,
                "workspaceSymbolProvider": True,
                "definitionProvider": True,
                "typeDefinitionProvider": True,
                "implementationProvider": True,
                "referencesProvider": True,
                "documentLinkProvider": {"resolveProvider": False},
                "inlayHintProvider": True,
                "documentHighlightProvider": True,
                "hoverProvider": True,
                "signatureHelpProvider": {
                    "triggerCharacters": ["(", ","],
                },
                "renameProvider": {"prepareProvider": True},
                "codeActionProvider": {
                    "codeActionKinds": ["quickfix", "refactor.rewrite"],
                    "resolveProvider": False,
                },
                "completionProvider": {
                    "triggerCharacters": ["."],
                    "resolveProvider": False,
                },
                "foldingRangeProvider": True,
                "selectionRangeProvider": True,
                "semanticTokensProvider": {
                    "legend": {
                        "tokenTypes": TOKEN_TYPES,
                        "tokenModifiers": TOKEN_MODIFIERS,
                    },
                    "full": {"delta": True},
                    "range": True,
                },
                "diagnosticProvider": {
                    "interFileDependencies": False,
                    "workspaceDiagnostics": False,
                },
            },
            "serverInfo": {"name": "rattle-lsp", "version": __version__},
        }

    def _req_shutdown(self, params: Dict[str, Any]) -> None:
        self.shutdown_requested = True
        return None

    def _req_document_symbol(self, params: Dict[str, Any]) -> Any:
        uri = (params.get("textDocument") or {}).get("uri") or ""
        path = self._ensure_document(uri)
        if not path:
            return []
        return self.index.document_symbols(path)

    def _req_workspace_symbol(self, params: Dict[str, Any]) -> Any:
        query = params.get("query") or ""
        defs = self.index.workspace_symbols(query)
        return [
            d.to_symbol_information(self.path_to_uri(d.file)) for d in defs
        ]

    def _req_diagnostic(self, params: Dict[str, Any]) -> Any:
        uri = (params.get("textDocument") or {}).get("uri") or ""
        path = self._ensure_document(uri)
        items = self._diagnostics_for(path) if path else []
        return {"kind": "full", "items": items}

    # Feature requests are implemented in features.py (imported lazily so the
    # core server has no hard dependency on them).
    def _req_definition(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.definition(self, params)

    def _req_references(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.references(self, params)

    def _req_document_highlight(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.document_highlight(self, params)

    def _req_hover(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.hover(self, params)

    def _req_prepare_rename(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.prepare_rename(self, params)

    def _req_rename(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.rename_response(self, params)

    def _req_completion(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.completion(self, params)

    def _req_folding_range(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.folding_range(self, params)

    def _req_selection_range(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.selection_range(self, params)

    def _req_implementation(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.implementation(self, params)

    def _req_type_definition(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.type_definition(self, params)

    def _req_document_link(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.document_link(self, params)

    def _req_inlay_hint(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.inlay_hint(self, params)

    def _req_code_action(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.code_action(self, params)

    def _req_signature_help(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.signature_help(self, params)

    def _req_semantic_tokens(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.semantic_tokens(self, params)

    def _req_semantic_tokens_delta(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.semantic_tokens_delta(self, params)

    def _req_semantic_tokens_range(self, params: Dict[str, Any]) -> Any:
        from . import features

        return features.semantic_tokens_range(self, params)

    _REQUESTS = {
        "initialize": _req_initialize,
        "shutdown": _req_shutdown,
        "textDocument/documentSymbol": _req_document_symbol,
        "workspace/symbol": _req_workspace_symbol,
        "textDocument/diagnostic": _req_diagnostic,
        "textDocument/definition": _req_definition,
        "textDocument/typeDefinition": _req_type_definition,
        "textDocument/implementation": _req_implementation,
        "textDocument/documentLink": _req_document_link,
        "textDocument/inlayHint": _req_inlay_hint,
        "textDocument/references": _req_references,
        "textDocument/documentHighlight": _req_document_highlight,
        "textDocument/hover": _req_hover,
        "textDocument/signatureHelp": _req_signature_help,
        "textDocument/prepareRename": _req_prepare_rename,
        "textDocument/rename": _req_rename,
        "textDocument/codeAction": _req_code_action,
        "textDocument/completion": _req_completion,
        "textDocument/foldingRange": _req_folding_range,
        "textDocument/selectionRange": _req_selection_range,
        "textDocument/semanticTokens/full": _req_semantic_tokens,
        "textDocument/semanticTokens/full/delta": _req_semantic_tokens_delta,
        "textDocument/semanticTokens/range": _req_semantic_tokens_range,
    }


def serve_stdio() -> int:
    """Run the LSP loop over stdin/stdout until EOF or exit."""
    in_stream = sys.stdin.buffer
    out_stream = sys.stdout.buffer
    server = Server(out_stream)
    while True:
        try:
            message = read_message(in_stream)
        except ProtocolError as exc:
            print(f"rattle-lsp: protocol error: {exc}", file=sys.stderr)
            return 1
        if message is None:
            break
        response = server.handle(message)
        if response is not None:
            write_message(out_stream, response)
        if server.exit_requested:
            break
    return 0 if server.shutdown_requested else 1
