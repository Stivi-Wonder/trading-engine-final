"""
order_manager.py
----------------
Higher-level orchestration on top of the MatchingEngine:

* Tracks every order ever created (full history)
* Handles STOP_LIMIT trigger logic when prices move
* Implements OCO (One-Cancels-the-Other) — fills on one leg cancel the other
* Implements OTO (One-Triggers-the-Other) — fills on leg 1 submit leg 2
* Provides a single `submit()` entry point for any order type
"""

from __future__ import annotations

from typing import Dict, List, Optional

from enums import OrderStatus, OrderType, Side, TimeInForce
from matching_engine import MatchingEngine
from order import OCOOrder, OTOOrder, Order, Trade
from utils import setup_logger

logger = setup_logger("order_manager")


class OrderManager:
    """High-level facade over the MatchingEngine."""

    def __init__(self, engine: MatchingEngine):
        self.engine = engine
        # Engine fires this whenever any trade happens — we hook into it
        self.engine._trade_callback = self._on_trade

        # Full order registry
        self.orders: Dict[str, Order] = {}

        # Pending stop orders awaiting trigger:  order_id -> Order
        self.pending_stops: Dict[str, Order] = {}

        # OCO linkage:  keyed by oco_id
        self.oco_groups: Dict[str, OCOOrder] = {}

        # OTO linkage:  keyed by primary order id
        self.oto_groups: Dict[str, OTOOrder] = {}

    # ============================================================== submit dispatch
    def submit(self, order: Order) -> List[Trade]:
        """Submit a single (non-composite) order. No balance restrictions."""
        self.orders[order.order_id] = order

        if order.order_type == OrderType.STOP_LIMIT:
            return self._submit_stop_limit(order)
        return self.engine.submit(order)

    def submit_oco(self, oco: OCOOrder) -> None:
        """
        Submit an OCO pair. Both legs are placed; if either fills (even partially),
        the other is cancelled.
        """
        # Link both legs to the OCO group
        oco.limit_order.parent_id = oco.oco_id
        oco.stop_order.parent_id = oco.oco_id
        oco.limit_order.linked_order_id = oco.stop_order.order_id
        oco.stop_order.linked_order_id = oco.limit_order.order_id

        self.oco_groups[oco.oco_id] = oco
        logger.info("OCO group %s created (limit=%s, stop=%s)",
                    oco.oco_id, oco.limit_order.order_id, oco.stop_order.order_id)

        # Submit each leg through the normal pipeline
        self.submit(oco.limit_order)
        self.submit(oco.stop_order)

    def submit_oto(self, oto: OTOOrder) -> None:
        """
        Submit an OTO pair. The primary is sent immediately; the secondary sits
        in PENDING until the primary fills.
        """
        oto.primary_order.linked_order_id = oto.secondary_order.order_id
        oto.secondary_order.parent_id = oto.oto_id
        oto.secondary_order.status = OrderStatus.PENDING

        self.oto_groups[oto.primary_order.order_id] = oto
        self.orders[oto.secondary_order.order_id] = oto.secondary_order

        logger.info("OTO group %s: primary=%s pending=%s",
                    oto.oto_id, oto.primary_order.order_id, oto.secondary_order.order_id)

        self.submit(oto.primary_order)

    # ============================================================== cancellation
    def cancel(self, order_id: str) -> bool:
        order = self.orders.get(order_id)
        if order is None:
            return False
        if order_id in self.pending_stops:
            self.pending_stops.pop(order_id)
            order.status = OrderStatus.CANCELLED
            logger.info("Pending stop %s cancelled", order_id)
            return True
        return self.engine.cancel(order_id)

    # ============================================================== stop-limit handling
    def _submit_stop_limit(self, order: Order) -> List[Trade]:
        """Park a STOP_LIMIT order until the trigger price is hit."""
        order.status = OrderStatus.PENDING
        self.pending_stops[order.order_id] = order
        logger.info("STOP_LIMIT %s parked, stop=%s limit=%s",
                    order.order_id, order.stop_price, order.price)
        return []

    def on_price_update(self, price: float) -> None:
        """
        Forwarded by the market-data feed. We:
          1. Update the engine's last_price
          2. Check every pending stop for activation
        """
        self.engine.on_price_update(price)
        self._check_stop_triggers(price)

    def _check_stop_triggers(self, price: float) -> None:
        """
        BUY  STOP_LIMIT triggers when price >= stop_price (price rising into resistance)
        SELL STOP_LIMIT triggers when price <= stop_price (price falling through support)
        """
        triggered: List[str] = []
        for oid, order in self.pending_stops.items():
            if (order.side == Side.BUY and price >= order.stop_price) or \
               (order.side == Side.SELL and price <= order.stop_price):
                triggered.append(oid)

        for oid in triggered:
            order = self.pending_stops.pop(oid)
            logger.info("STOP triggered for %s at price %s", oid, price)
            # Convert into a plain LIMIT order and resubmit
            order.order_type = OrderType.LIMIT
            order.status = OrderStatus.CREATED
            self.engine.submit(order)

    # ============================================================== trade callback (OCO/OTO bookkeeping)
    def _on_trade(self, trade: Trade, taker: Order, maker: Order) -> None:
        """Called by the engine after every fill — OCO/OTO bookkeeping."""
        for order in (taker, maker):
            # --- OCO: cancel the sibling ---
            if order.parent_id and order.parent_id in self.oco_groups and order.linked_order_id:
                sibling_id = order.linked_order_id
                sibling = self.orders.get(sibling_id)
                if sibling and sibling.is_active:
                    logger.info("OCO: %s filled -> cancelling sibling %s",
                                order.order_id, sibling_id)
                    self.cancel(sibling_id)
                elif sibling and sibling.order_id in self.pending_stops:
                    self.cancel(sibling_id)

            # --- OTO: when primary FILLS, activate the secondary ---
            if order.order_id in self.oto_groups and order.status == OrderStatus.FILLED:
                oto = self.oto_groups[order.order_id]
                secondary = oto.secondary_order
                logger.info("OTO: primary %s filled -> activating secondary %s",
                            order.order_id, secondary.order_id)
                secondary.status = OrderStatus.CREATED
                self.submit(secondary)

    # ============================================================== query helpers
    def get_order(self, order_id: str) -> Optional[Order]:
        return self.orders.get(order_id)

    def open_orders(self) -> List[Order]:
        return [o for o in self.orders.values() if o.is_active]

    def all_trades(self) -> List[Trade]:
        return self.engine.trades
