"""
order_book.py
-------------
A price-time priority order book for a single symbol.

Internal structure
~~~~~~~~~~~~~~~~~~
* `bids` — dict[price, deque[Order]]  (we want highest price first)
* `asks` — dict[price, deque[Order]]  (we want lowest price first)

Within each price level orders are stored in arrival order (a deque), giving us
FIFO time priority. We use `sortedcontainers.SortedDict` so that "best price"
lookups are O(log n) and iteration is in sorted order.
"""

from __future__ import annotations

from collections import deque
from typing import Deque, Iterator, List, Optional, Tuple

from sortedcontainers import SortedDict

from enums import OrderStatus, Side
from order import Order


class OrderBook:
    """Single-symbol price-time priority book."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        # bids: high→low, asks: low→high. We invert the bid key for natural iteration.
        self.bids: SortedDict[float, Deque[Order]] = SortedDict(lambda p: -p)
        self.asks: SortedDict[float, Deque[Order]] = SortedDict()
        # Fast lookup by order_id for cancels
        self._orders_by_id: dict[str, Order] = {}

    # -------------------------------------------------------------- add / cancel
    def add_order(self, order: Order) -> None:
        """Insert a resting (limit) order onto the book."""
        book_side = self.bids if order.side == Side.BUY else self.asks
        price_level = book_side.setdefault(order.price, deque())
        price_level.append(order)
        self._orders_by_id[order.order_id] = order
        # Preserve PARTIALLY_FILLED status — only fully-virgin orders become OPEN
        if order.status != OrderStatus.PARTIALLY_FILLED:
            order.status = OrderStatus.OPEN

    def cancel_order(self, order_id: str) -> Optional[Order]:
        """Remove an order from the book. Returns it, or None if not present."""
        order = self._orders_by_id.pop(order_id, None)
        if order is None:
            return None
        book_side = self.bids if order.side == Side.BUY else self.asks
        level = book_side.get(order.price)
        if level is not None:
            try:
                level.remove(order)
            except ValueError:
                pass
            if not level:
                del book_side[order.price]
        order.status = OrderStatus.CANCELLED
        return order

    # -------------------------------------------------------------- best prices
    def best_bid(self) -> Optional[float]:
        return next(iter(self.bids), None) if self.bids else None

    def best_ask(self) -> Optional[float]:
        return next(iter(self.asks), None) if self.asks else None

    def spread(self) -> Optional[float]:
        bb, ba = self.best_bid(), self.best_ask()
        return (ba - bb) if (bb is not None and ba is not None) else None

    def mid_price(self) -> Optional[float]:
        bb, ba = self.best_bid(), self.best_ask()
        return (bb + ba) / 2 if (bb is not None and ba is not None) else None

    # -------------------------------------------------------------- matching iteration helpers
    def iter_opposite_side(self, side: Side) -> Iterator[Tuple[float, Deque[Order]]]:
        """
        Yield (price, queue) tuples from the side OPPOSITE to `side`,
        in the order a taker would consume them (best price first).
        """
        book = self.asks if side == Side.BUY else self.bids
        for price in list(book.keys()):
            yield price, book[price]

    def remove_empty_level(self, taker_side: Side, price: float) -> None:
        """
        Tidy up a fully-consumed price level on the side a taker just walked.

        Same convention as iter_opposite_side: pass the TAKER's side. A BUY taker
        consumes asks, so we clean the asks book; a SELL taker cleans the bids book.
        """
        book = self.asks if taker_side == Side.BUY else self.bids
        if price in book and not book[price]:
            del book[price]

    # -------------------------------------------------------------- introspection
    def snapshot(self, depth: int = 5) -> dict:
        """Return a top-N depth snapshot — handy for logging and APIs."""
        bids: List[List[float]] = []
        for price, queue in list(self.bids.items())[:depth]:
            bids.append([price, sum(o.remaining_quantity for o in queue)])
        asks: List[List[float]] = []
        for price, queue in list(self.asks.items())[:depth]:
            asks.append([price, sum(o.remaining_quantity for o in queue)])
        return {"symbol": self.symbol, "bids": bids, "asks": asks}

    def __repr__(self) -> str:
        return (
            f"OrderBook(symbol={self.symbol}, "
            f"best_bid={self.best_bid()}, best_ask={self.best_ask()}, "
            f"bid_levels={len(self.bids)}, ask_levels={len(self.asks)})"
        )
