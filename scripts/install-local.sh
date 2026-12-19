#!/usr/bin/env bash
# Install rattle-lsp into a private venv and create the launcher in ~/.local/bin.
#
# Environment overrides:
#   RATTLE_LSP_HOME    install prefix (default: ~/.local/share/rattle-lsp)
#   BIN_DIR            launcher directory (default: ~/.local/bin)
#   TREE_SITTER_VERSION (default: 0.26.1)
#   TREE_SITTER_RATTLE_WHEEL  path to a tree_sitter_rattle-*.whl
#   RATTLE_LSP_WHEEL   path to a rattle_lsp-*.whl (default: dist/*.whl)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${RATTLE_LSP_HOME:-$HOME/.local/share/rattle-lsp}"
VENV="$PREFIX/venv"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
PYTHON="${PYTHON:-python3}"
TS_VERSION="${TREE_SITTER_VERSION:-0.26.1}"
RATTLE_WHEEL="${TREE_SITTER_RATTLE_WHEEL:-}"
LSP_WHEEL="${RATTLE_LSP_WHEEL:-}"

mkdir -p "$PREFIX" "$BIN_DIR"

if [ ! -x "$VENV/bin/python3" ]; then
    if command -v uv >/dev/null 2>&1; then
        uv venv --python "$PYTHON" "$VENV"
    else
        "$PYTHON" -m venv "$VENV"
    fi
fi

if command -v uv >/dev/null 2>&1; then
    PIP=(uv pip install --python "$VENV/bin/python3")
else
    PIP=("$VENV/bin/python3" -m pip install)
fi

if [ -z "$RATTLE_WHEEL" ]; then
    for cand in \
        "$HOME/dev/plugins/tree-sitter-rattle/dist"/tree_sitter_rattle-*.whl \
        "$ROOT"/dist/tree_sitter_rattle-*.whl; do
        [ -f "$cand" ] && RATTLE_WHEEL="$cand"
    done
fi
if [ -z "$RATTLE_WHEEL" ] || [ ! -f "$RATTLE_WHEEL" ]; then
    echo "install-local: tree-sitter-rattle wheel fehlt." >&2
    echo "  Erwartet unter ~/dev/plugins/tree-sitter-rattle/dist/ oder setze TREE_SITTER_RATTLE_WHEEL." >&2
    exit 1
fi

if [ -z "$LSP_WHEEL" ]; then
    latest="$(ls -1 "$ROOT"/dist/rattle_lsp-*.whl 2>/dev/null | sort -V | tail -n 1 || true)"
    [ -n "$latest" ] && LSP_WHEEL="$latest"
fi

"${PIP[@]}" "tree-sitter==$TS_VERSION" "$RATTLE_WHEEL"

if [ -n "$LSP_WHEEL" ] && [ -f "$LSP_WHEEL" ]; then
    "${PIP[@]}" --no-deps --reinstall "$LSP_WHEEL"
else
    "${PIP[@]}" --no-deps --reinstall -e "$ROOT"
fi

cat > "$BIN_DIR/rattle-lsp" <<EOF
#!/bin/sh
exec "$VENV/bin/python3" -m rattle_lsp "\$@"
EOF
chmod +x "$BIN_DIR/rattle-lsp"

echo "installed: $VENV"
echo "launcher:  $BIN_DIR/rattle-lsp ($("$BIN_DIR/rattle-lsp" --version))"
