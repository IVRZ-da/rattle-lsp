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
        dist/rattle_lsp-0.1.0-py3-none-any.whl

## Usage

    rattle-lsp --stdio      # LSP over stdio
    rattle-lsp --version

Any LSP client: the server language id is `rattle`, file extension `.rt`.

## Implemented capabilities

| Capability | Notes |
|---|---|
| Diagnostics | tree-sitter `ERROR`/`MISSING` nodes, pushed on open/change and for `textDocument/diagnostic` |
| documentSymbol / workspace/symbol | items from item nodes (`fn`, `struct`, `enum`, `trait`, `impl`, `mod`, `type`, `const`, `static`, `macro`, `use`), nested fields/variants/methods |
| definition / references | local bindings (parameters, `let`) -> file -> workspace index of `.rt` files |
| documentHighlight | occurrences of the identifier in the document |
| hover | signature (name, parameters, return type, contract clauses) plus preceding doc comments; keyword descriptions |
| rename / prepareRename | name-based rename across the workspace (`fileChanges`); not scope-aware |
| completion | keywords, contract clause words, primitive types, symbols from the document/workspace |
| foldingRange / selectionRange | item/block spans and AST ancestor chain |
| semanticTokens | full-document tokens from the tree-sitter leaves |

## Honest limits

- Syntax only: no type checking, no contract/proof semantics and no AnTT analysis inside
  contract blocks (the grammar keeps AnTT bodies opaque as `antt_block`).
- Name-based navigation/rename: shadowing, overloads and same-named items in different
  scopes are not resolved. Expect multiple or wrong results in ambiguous code.
- No formatting, no code actions, no call/type hierarchy.
- Proof goals and type errors need the compiler (`rattle build --unproved` / bazel); this
  server never executes build files.

## Development

    python3 -m pytest -q

## License

MIT (see LICENSE). Rattle language reference: Apache-2.0, Anthropic PBC.
