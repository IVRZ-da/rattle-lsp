# rattle-lsp

Tree-sitter based Language Server for [Rattle](https://github.com/anthropics/rattle) (`.rt`).

Rattle has no upstream language server for `.rt` files (only `antt lsp` for AnTT proof
files in `.antt`). This server fills the syntax layer: syntax diagnostics from the
tree-sitter grammar, symbols, navigation, hover, rename, completion, folding and
semantic tokens — without the Rattle compiler and without a Bazel setup.

It uses the grammar from
[tree-sitter-rattle](https://github.com/IVRZ-da/tree-sitter-rattle) and is designed to be
launched by `code_intel`'s LSP bridge (`rattle-lsp --stdio`), as well as by any LSP
client (Neovim, Helix, ...).

## Install (local)

    bash scripts/install-local.sh

Creates a private venv at `~/.local/share/rattle-lsp/venv`, installs `tree-sitter`,
the `tree-sitter-rattle` wheel and this package, and places the launcher
`~/.local/bin/rattle-lsp`.

Manual:

    uv venv ~/.local/share/rattle-lsp/venv
    uv pip install --python ~/.local/share/rattle-lsp/venv/bin/python3 \
        tree-sitter==0.26.1 \
        /path/to/tree_sitter_rattle-0.1.6-*.whl \
        dist/rattle_lsp-0.1.1-py3-none-any.whl

## Usage

    rattle-lsp --stdio      # LSP over stdio
    rattle-lsp --version

Any LSP client: the server language id is `rattle`, file extension `.rt`.

## Implemented capabilities

| Capability | Notes |
|---|---|
| Diagnostics | syntax `ERROR`/`MISSING` nodes (named: `expected ';'`) plus hints for unused variables, needless `mut`, unused imports |
| documentSymbol / workspace/symbol | items from item nodes (`fn`, `struct`, `enum`, `trait`, `impl`, `mod`, `type`, `const`, `static`, `macro`), nested fields/variants/methods |
| definition / references / documentHighlight | scope-aware for locals (parameters, `let`, `for`, `if let`, `while let`, `match` arms, closure params); items via workspace index |
| hover | signature (name, parameters, return type, contract clauses) plus preceding doc comments; local bindings; keyword descriptions |
| rename / prepareRename | scope-aware for local bindings (only the same binding is touched); workspace name-based for items |
| completion | prefix + context filter (member context after `.`/`::`), keywords, primitives, document/workspace symbols, honest `isIncomplete` |
| signatureHelp | parameter list plus `requires`/`ensures`/`always` contract clauses, active parameter from commas |
| codeAction | add `requires`/`ensures` clauses, `prove! { }` block, doc comment, `use crate::…` quickfix |
| inlayHint | parameter names at call sites (skipped when the argument already has that name) |
| implementation / typeDefinition | trait impls (`impl Trait for Type`); type behind a local/parameter type annotation |
| documentLink | `mod name;` and `use` paths pointing to sibling `.rt` files |
| foldingRange / selectionRange | items/blocks, `use_list`, `match_arm`, `clause_list`, `antt_block`; AST ancestor chain |
| semanticTokens | cached per document; scope-aware token types; `range` and `full/delta` |
| Sync | incremental `didChange` (`change=2`) with `tree.edit`, `didSave`, `workspace/didChangeWatchedFiles` |

## Honest limits

- Syntax only: no type checking, no contract/proof semantics and no AnTT analysis inside
  contract blocks (the grammar keeps AnTT bodies opaque as `antt_block`).
- Locals are scope-aware; cross-file items are still matched by name (no trait/impl
  resolution for navigation, no overload resolution).
- No formatting, no call hierarchy and no real type inference (inlay hints show
  parameter names, `typeDefinition` reads explicit type annotations only).
- Proof goals and type errors need the compiler (`rattle build --unproved` / bazel); this
  server never executes build files.

## Development

    python3 -m pytest -q

## License

MIT (see LICENSE). Rattle language reference: Apache-2.0, Anthropic PBC.
