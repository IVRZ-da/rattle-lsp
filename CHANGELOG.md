# Changelog

## 0.1.2

- Kompatibilitaet mit tree-sitter-rattle 0.1.7: `let` in Bedingungen ist jetzt
  `let_expression` (Rattles expression-`let`) statt `let_condition`/`let_chain`;
  `scopes.py` sammelt beide Node-Typen, damit `if let`/`while let` und
  `&&`-Ketten weiter lokale Bindungen aufloesen.
- Test `test_missing_semicolon_is_named` nutzt ein const-Item als Beispiel
  (`let ... = ...` am Blockende ist in 0.1.7 eine gueltige let_expression).

## 0.1.1

- Scope-aware lokale Navigation: neues Modul `scopes.py` loest Parameter,
  `let`, `for`, `if let`, `while let`, `match`-Arme und Closure-Parameter mit
  Block-Sichtbarkeit und Shadowing auf; Definition, References,
  DocumentHighlight und Rename treffen nur noch den tatsaechlichen Scope
  (kein Umbenennen gleichnamiger Locals in anderen Funktionen). Item-Rename
  ueberspringt lokale Bindungen.
- Index: Disk-Document/Tree-Cache mit mtime+size-Invalidierung,
  `didSave`-Refresh, `workspace/didChangeWatchedFiles`, `didChange` vor
  `didOpen` nutzt den Datei-Inhalt; inkrementeller Sync (`change=2`) mit
  `tree.edit` + inkrementellem Reparse.
- Semantic Tokens: Cache pro Dokument, `semanticTokens/range` und
  `full/delta` (resultId), scope-genaue Typen (Parameter/Local/Property/Type).
- Neue LSP-Features: `signatureHelp` (Parameter + Rattle-Contract-Klauseln),
  `codeAction` (`requires`/`ensures`-Geruest, `prove!`-Block, Doc-Kommentar,
  `use`-Quickfix), `inlayHint` (Parameternamen an Call-Sites),
  `implementation`, `typeDefinition`, `documentLink` (mod/use).
- Folding fuer `use_list`, `match_arm`, `clause_list`.
- Completion: Prefix- und Kontextfilter (Member-Kontext nach `.`/`::`),
  ehrliches `isIncomplete` beim 400er-Cap, doppeltes `const` bereinigt.
- Diagnostics: MISSING-Tokens benannt (`expected ';'`), Hinweise auf
  unbenutzte Variablen, unnötiges `mut` und unbenutzte Imports.
- Protokoll: Exit-Code 1 ohne `shutdown`, Shutdown-Guard, `$/cancelRequest`,
  `--log-level` mit stderr-Logging.

## 0.1.0

- Erstfassung: tree-sitter-basierter Language Server fuer Rattle (`.rt`), eigenstaendig
  (Python >= 3.10, stdlib JSON-RPC, `tree-sitter` + `tree-sitter-rattle`).
- Protokoll: Content-Length-Framing, initialize/initialized/shutdown/exit,
  didOpen/didChange/didClose, publishDiagnostics + Pull-Diagnostic.
- Features: Document-/Workspace-Symbole, Definition, References, DocumentHighlight,
  Hover, Rename (prepareRename + WorkspaceEdit), Completion, FoldingRange,
  SelectionRange, SemanticTokens (full).
