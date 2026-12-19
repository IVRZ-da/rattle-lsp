# Changelog

## 0.1.0

- Erstfassung: tree-sitter-basierter Language Server fuer Rattle (`.rt`), eigenstaendig
  (Python >= 3.10, stdlib JSON-RPC, `tree-sitter` + `tree-sitter-rattle`).
- Protokoll: Content-Length-Framing, initialize/initialized/shutdown/exit,
  didOpen/didChange/didClose, publishDiagnostics + Pull-Diagnostic.
- Features: Document-/Workspace-Symbole, Definition, References, DocumentHighlight,
  Hover, Rename (prepareRename + WorkspaceEdit), Completion, FoldingRange,
  SelectionRange, SemanticTokens (full).
