"""Structured logging setup for the CLI and library code.

Messages use ``key=value`` structure so logs stay greppable without a
third-party dependency.
"""

from __future__ import annotations

import logging
import sys

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s %(message)s"


def configure_logging(verbosity: int = 0) -> None:
    """Configure root logging. verbosity: 0=INFO, 1=DEBUG, <0=WARNING."""
    level = logging.INFO
    if verbosity > 0:
        level = logging.DEBUG
    elif verbosity < 0:
        level = logging.WARNING
    logging.basicConfig(level=level, format=_FORMAT, stream=sys.stderr, force=True)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
