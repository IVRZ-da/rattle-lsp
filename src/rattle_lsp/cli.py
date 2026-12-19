"""Command line entry point for rattle-lsp."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import List, Optional

from . import __version__


def setup_logging(level: str = "WARNING") -> logging.Logger:
    """Log to stderr only (stdout carries the LSP stream)."""
    logger = logging.getLogger("rattle_lsp")
    logger.setLevel(getattr(logging, str(level).upper(), logging.WARNING))
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("rattle-lsp %(levelname)s %(name)s: %(message)s")
    )
    logger.handlers = [handler]
    logger.propagate = False
    return logger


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
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="WARNING",
        help="log level written to stderr (default: WARNING)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return 0
    setup_logging(args.log_level)
    # --stdio is the only transport; also the default when no flag is given.
    from .server import serve_stdio

    return serve_stdio()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
