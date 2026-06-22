"""
utils.py
--------
Small helpers shared across modules: ID generation, timestamps, logging setup.
"""

import logging
import sys
import time
import uuid
from typing import Optional


def generate_order_id(prefix: str = "ORD") -> str:
    """Generate a unique, human-readable order ID."""
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def generate_trade_id() -> str:
    """Generate a unique trade ID."""
    return f"TRD-{uuid.uuid4().hex[:10].upper()}"


def now_ms() -> int:
    """Current unix epoch in milliseconds — Binance's standard timestamp format."""
    return int(time.time() * 1000)


def setup_logger(name: str = "trading_engine", level: int = logging.INFO) -> logging.Logger:
    """Configure a single shared logger with a clean format."""
    logger = logging.getLogger(name)
    if logger.handlers:                                   # don't double-attach handlers
        return logger
    logger.setLevel(level)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    ))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def safe_float(value, default: float = 0.0) -> float:
    """Convert to float, falling back to default on failure (useful for API payloads)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
