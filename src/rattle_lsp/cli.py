"""Command line entry point for rattle-lsp."""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rattle-lsp",
        description="Tree-sitter based Language Server for Rattle (.rt)",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="speak LSP over stdin/stdout (default)",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="print version and exit",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return 0
    # --stdio is the only transport; also the default when no flag is given.
    from .server import serve_stdio

    return serve_stdio()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
