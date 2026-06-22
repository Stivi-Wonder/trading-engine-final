"""
enums.py
--------
Centralised enums for the trading engine. Using enums (instead of raw strings)
eliminates typos and makes invalid states unrepresentable.
"""

from enum import Enum


class OrderType(str, Enum):
    """Supported order types. Inherits from str so values are JSON-serialisable."""
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_LIMIT = "STOP_LIMIT"
    OCO = "OCO"            # One-Cancels-the-Other (composite)
    OTO = "OTO"            # One-Triggers-the-Other (composite)


class Side(str, Enum):
    """Order side."""
    BUY = "BUY"
    SELL = "SELL"


class OrderStatus(str, Enum):
    """Full lifecycle states an order can pass through."""
    CREATED = "CREATED"                  # Constructed in memory, not yet sent
    SUBMITTED = "SUBMITTED"              # Sent to matching engine
    OPEN = "OPEN"                        # Resting on the book
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    PENDING = "PENDING"                  # For stop / OTO leg-2 orders waiting for trigger


class TimeInForce(str, Enum):
    """Time-in-force directives."""
    GTC = "GTC"   # Good-Til-Cancelled
    IOC = "IOC"   # Immediate-Or-Cancel  (fill what you can, cancel the rest)
    FOK = "FOK"   # Fill-Or-Kill         (fill fully or cancel everything)
