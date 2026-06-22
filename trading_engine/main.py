"""
main.py
-------
Console demonstration of the matching engine — no server, no frontend.
Shows every supported order type and the stop/OCO/OTO trigger cascades
directly in the logs.

Usage:
    python main.py
"""

from __future__ import annotations

import os
import random

from enums import OrderType, Side
from matching_engine import MatchingEngine
from order import OCOOrder, OTOOrder, Order
from order_manager import OrderManager
from utils import setup_logger

logger = setup_logger("main")

SYMBOL = os.getenv("SYMBOL", "BTCUSDT")


def seed_demo_orders(manager: OrderManager, mid_price: float) -> None:
    """Pre-populate the book with resting liquidity (the 'market maker')."""
    for i in range(1, 6):
        manager.submit(Order(
            symbol=SYMBOL, side=Side.BUY, order_type=OrderType.LIMIT,
            quantity=0.5, price=mid_price - i * 10,
        ))
        manager.submit(Order(
            symbol=SYMBOL, side=Side.SELL, order_type=OrderType.LIMIT,
            quantity=0.5, price=mid_price + i * 10,
        ))
    logger.info("Seeded demo book around %s", mid_price)
    logger.info("Book snapshot: %s", manager.engine.book.snapshot())


def demonstrate_order_types(manager: OrderManager, mid_price: float) -> None:
    """Fire one of every order type to show the lifecycle in logs."""
    # 1) MARKET order — fills immediately against the best ask
    logger.info("--- MARKET buy demo ---")
    manager.submit(Order(symbol=SYMBOL, side=Side.BUY, order_type=OrderType.MARKET, quantity=0.2))

    # 2) LIMIT order that rests
    logger.info("--- LIMIT sell (rests) demo ---")
    manager.submit(Order(
        symbol=SYMBOL, side=Side.SELL, order_type=OrderType.LIMIT,
        quantity=0.3, price=mid_price + 100,
    ))

    # 3) STOP_LIMIT — needs a price move to trigger
    logger.info("--- STOP_LIMIT buy demo ---")
    manager.submit(Order(
        symbol=SYMBOL, side=Side.BUY, order_type=OrderType.STOP_LIMIT,
        quantity=0.1, stop_price=mid_price + 50, price=mid_price + 60,
    ))

    # 4) OCO — take-profit limit SELL + stop-loss STOP_LIMIT SELL
    logger.info("--- OCO demo ---")
    oco = OCOOrder(
        limit_order=Order(symbol=SYMBOL, side=Side.SELL, order_type=OrderType.LIMIT,
                          quantity=0.1, price=mid_price + 200),
        stop_order=Order(symbol=SYMBOL, side=Side.SELL, order_type=OrderType.STOP_LIMIT,
                         quantity=0.1, stop_price=mid_price - 100, price=mid_price - 110),
    )
    manager.submit_oco(oco)

    # 5) OTO — buy LIMIT primary that, once filled, activates a SELL STOP_LIMIT
    logger.info("--- OTO demo ---")
    oto = OTOOrder(
        primary_order=Order(symbol=SYMBOL, side=Side.BUY, order_type=OrderType.LIMIT,
                            quantity=0.05, price=mid_price - 20),
        secondary_order=Order(symbol=SYMBOL, side=Side.SELL, order_type=OrderType.STOP_LIMIT,
                              quantity=0.05, stop_price=mid_price - 80, price=mid_price - 90),
    )
    manager.submit_oto(oto)


def main() -> None:
    mid_price = 60_000.0
    engine = MatchingEngine(symbol=SYMBOL)
    manager = OrderManager(engine)

    seed_demo_orders(manager, mid_price)
    demonstrate_order_types(manager, mid_price)

    # Random-walk price feed for 20 ticks — triggers stops along the way
    logger.info("--- price feed (20 ticks) ---")
    price = mid_price
    for _ in range(20):
        price += random.uniform(-25, 25)
        manager.on_price_update(price)

    logger.info("Total trades: %d", len(manager.all_trades()))
    logger.info("Open orders: %d", len(manager.open_orders()))
    logger.info("Final book: %s", engine.book.snapshot())


if __name__ == "__main__":
    main()
