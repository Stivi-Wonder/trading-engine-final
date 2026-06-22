"""
order.py
--------
Core data structures: Order, Trade, OCOOrder, OTOOrder.

Design notes
~~~~~~~~~~~~
* `Order` is a dataclass — mutable because status / filled_quantity change over time.
* `Trade` is frozen — once a fill happens, it's immutable history.
* OCO and OTO are *composite* orders that wrap two child Orders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from enums import OrderStatus, OrderType, Side, TimeInForce
from utils import generate_order_id, now_ms


# ---------------------------------------------------------------------------
# Trade — an immutable execution record produced when two orders match
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Trade:
    trade_id: str
    symbol: str
    price: float
    quantity: float
    buy_order_id: str
    sell_order_id: str
    timestamp: int                  # epoch ms
    aggressor_side: Side            # the order that crossed the spread

    def to_dict(self) -> dict:
        return {
            "trade_id": self.trade_id,
            "symbol": self.symbol,
            "price": self.price,
            "quantity": self.quantity,
            "buy_order_id": self.buy_order_id,
            "sell_order_id": self.sell_order_id,
            "timestamp": self.timestamp,
            "aggressor_side": self.aggressor_side.value,
        }


# ---------------------------------------------------------------------------
# Order — the canonical order object
# ---------------------------------------------------------------------------
@dataclass
class Order:
    symbol: str
    side: Side
    order_type: OrderType
    quantity: float
    price: Optional[float] = None           # required for LIMIT / STOP_LIMIT
    stop_price: Optional[float] = None      # required for STOP_LIMIT
    time_in_force: TimeInForce = TimeInForce.GTC

    # --- Auto-populated fields ---
    order_id: str = field(default_factory=generate_order_id)
    timestamp: int = field(default_factory=now_ms)
    status: OrderStatus = OrderStatus.CREATED
    filled_quantity: float = 0.0
    average_fill_price: float = 0.0
    trades: List[Trade] = field(default_factory=list)

    # --- Linkage for composite orders ---
    parent_id: Optional[str] = None      # set when this order is a leg of OCO/OTO
    linked_order_id: Optional[str] = None  # the "other" leg in OCO; the "next" leg in OTO

    # ------------------------------------------------------------------ helpers
    @property
    def remaining_quantity(self) -> float:
        return self.quantity - self.filled_quantity

    @property
    def is_active(self) -> bool:
        return self.status in (
            OrderStatus.SUBMITTED,
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.PENDING,
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        )

    # ------------------------------------------------------------------ validation
    def validate(self) -> Optional[str]:
        """Return None if valid, else a human-readable error string."""
        if self.quantity <= 0:
            return "quantity must be > 0"
        if self.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and (
            self.price is None or self.price <= 0
        ):
            return f"{self.order_type.value} order requires a positive price"
        if self.order_type == OrderType.STOP_LIMIT and (
            self.stop_price is None or self.stop_price <= 0
        ):
            return "STOP_LIMIT order requires a positive stop_price"
        return None

    # ------------------------------------------------------------------ fill bookkeeping
    def apply_fill(self, trade: Trade) -> None:
        """Update internal state after a partial or full fill."""
        new_filled = self.filled_quantity + trade.quantity
        # Volume-weighted average price
        self.average_fill_price = (
            (self.average_fill_price * self.filled_quantity) + (trade.price * trade.quantity)
        ) / new_filled
        self.filled_quantity = new_filled
        self.trades.append(trade)

        # Update status
        if self.filled_quantity >= self.quantity - 1e-12:    # tolerate float dust
            self.status = OrderStatus.FILLED
        else:
            self.status = OrderStatus.PARTIALLY_FILLED

    # ------------------------------------------------------------------ serialisation
    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": self.quantity,
            "price": self.price,
            "stop_price": self.stop_price,
            "time_in_force": self.time_in_force.value,
            "status": self.status.value,
            "filled_quantity": self.filled_quantity,
            "average_fill_price": self.average_fill_price,
            "timestamp": self.timestamp,
            "parent_id": self.parent_id,
            "linked_order_id": self.linked_order_id,
        }


# ---------------------------------------------------------------------------
# Composite orders
# ---------------------------------------------------------------------------
@dataclass
class OCOOrder:
    """
    One-Cancels-the-Other.

    Typical use: protect an open position with a take-profit LIMIT and a
    protective STOP_LIMIT. If either fills, the other must be cancelled.
    """
    limit_order: Order
    stop_order: Order
    oco_id: str = field(default_factory=lambda: generate_order_id("OCO"))


@dataclass
class OTOOrder:
    """
    One-Triggers-the-Other.

    Typical use: an entry LIMIT order, that — once filled — activates a
    protective STOP_LIMIT exit. The second leg sits in PENDING until the
    first fills.
    """
    primary_order: Order
    secondary_order: Order
    oto_id: str = field(default_factory=lambda: generate_order_id("OTO"))
