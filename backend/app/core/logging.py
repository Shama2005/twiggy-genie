"""Minimal structured logging configuration."""

import logging
import sys


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging with consistent timestamped formatting."""
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )
