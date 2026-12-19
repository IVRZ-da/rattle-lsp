"""Workspace index: open documents, cached trees, definitions, occurrences."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import symbols as sym
from .parser import parse_bytes
from .symbols import Definition
from .text import Document

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "target",
        "build",
        ".venv",
        "venv",
        "__pycache__",
        ".cache",
        "dist",
        ".pytest_cache",
    }
)

MAX_WORKSPACE_FILES = 2000


class WorkspaceIndex:
    """Holds open documents and a lazily built workspace symbol table."""

    def __init__(self) -> None:
        self.roots: List[Path] = []
        self.docs: Dict[str, Document] = {}
        self.trees: Dict[str, Any] = {}
        self.file_roots: Dict[str, List[Definition]] = {}
        self.file_defs: Dict[str, List[Definition]] = {}
        self.defs_by_name: Dict[str, List[Definition]] = {}
        self._scanned = False
        self._scan_attempted = False

    # -- roots / scanning --------------------------------------------------
    def set_roots(self, roots: Iterable[str]) -> None:
        self.roots = [Path(r).resolve() for r in roots if r]
        self._scanned = False
        self._scan_attempted = False

    def ensure_scanned(self) -> None:
        if self._scan_attempted:
            return
        self._scan_attempted = True
        count = 0
        for root in self.roots:
            if root.is_file():
                if root.suffix.lower() == ".rt":
                    self._index_path_from_disk(str(root))
                continue
            if not root.is_dir() or len(root.parts) <= 1:
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in SKIP_DIRS and not d.startswith("bazel-")
                )
                for filename in sorted(filenames):
                    if not filename.endswith(".rt"):
                        continue
                    path = str(Path(dirpath) / filename)
                    if path in self.file_defs:
                        continue
                    count += 1
                    if count > MAX_WORKSPACE_FILES:
                        return
                    self._index_path_from_disk(path)

    def _index_path_from_disk(self, path: str) -> None:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        self.index_text(path, text, store_only_defs=True)

    # -- indexing ----------------------------------------------------------
    def index_text(
        self,
        path: str,
        text: str,
        *,
        store_only_defs: bool = False,
        document: Optional[Document] = None,
        tree: Any = None,
    ) -> Tuple[Document, Any]:
        document = document or Document(text, path)
        tree = tree or parse_bytes(document.source_bytes)
        top, flat = sym.extract_definitions(document, tree.root_node)
        self._drop_file_definitions(path)
        self.file_roots[path] = top
        self.file_defs[path] = flat
        for defn in flat:
            self.defs_by_name.setdefault(defn.name, []).append(defn)
        if not store_only_defs:
            self.docs[path] = document
            self.trees[path] = tree
        return document, tree

    def _drop_file_definitions(self, path: str) -> None:
        for old in self.file_defs.get(path, []):
            bucket = self.defs_by_name.get(old.name)
            if bucket:
                self.defs_by_name[old.name] = [d for d in bucket if d.file != path]
                if not self.defs_by_name[old.name]:
                    del self.defs_by_name[old.name]

    # -- document access ---------------------------------------------------
    def open_document(self, path: str, text: str) -> Tuple[Document, Any]:
        return self.index_text(path, text)

    def close_document(self, path: str) -> None:
        self.docs.pop(path, None)
        self.trees.pop(path, None)

    def document_and_tree(self, path: str) -> Optional[Tuple[Document, Any]]:
        if path in self.docs:
            return self.docs[path], self.trees[path]
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        document = Document(text, path)
        return document, parse_bytes(document.source_bytes)

    # -- lookups -----------------------------------------------------------
    def definitions_for(self, name: str, current_file: str = "") -> List[Definition]:
        self.ensure_scanned()
        candidates = self.defs_by_name.get(name, [])
        current = [d for d in candidates if d.file == current_file]
        others = [d for d in candidates if d.file != current_file]
        return current + others

    def document_symbols(self, path: str) -> List[Dict[str, Any]]:
        roots = self.file_roots.get(path)
        if roots is None:
            pair = self.document_and_tree(path)
            if pair is None:
                return []
            document, tree = pair
            roots, _ = sym.extract_definitions(document, tree.root_node)
        return [d.to_document_symbol() for d in roots]

    def workspace_symbols(self, query: str) -> List[Definition]:
        self.ensure_scanned()
        needle = (query or "").lower()
        out: List[Definition] = []
        for name in sorted(self.defs_by_name):
            if needle and needle not in name.lower():
                continue
            out.extend(self.defs_by_name[name])
            if len(out) >= 500:
                break
        return out

    def all_known_paths(self) -> List[str]:
        self.ensure_scanned()
        return sorted(set(self.file_defs) | set(self.docs))

    def find_occurrences(
        self, name: str, include_declaration: bool = True
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """All identifier occurrences of *name* across workspace and open files."""
        name_bytes = name.encode("utf-8")
        self.ensure_scanned()
        declarations = {
            (
                d.file,
                d.selection_range["start"]["line"],
                d.selection_range["start"]["character"],
                d.selection_range["end"]["line"],
                d.selection_range["end"]["character"],
            )
            for d in self.defs_by_name.get(name, [])
        }
        results: List[Tuple[str, Dict[str, Any]]] = []
        for path in self.all_known_paths():
            pair = self.document_and_tree(path)
            if pair is None:
                continue
            document, tree = pair
            root = tree.root_node
            for node in sym.identifier_nodes(root, document.source_bytes, name_bytes):
                rng = document.range_from_bytes(node.start_byte, node.end_byte)
                key = (
                    path,
                    rng["start"]["line"],
                    rng["start"]["character"],
                    rng["end"]["line"],
                    rng["end"]["character"],
                )
                if not include_declaration and key in declarations:
                    continue
                results.append((path, rng))
        return results
