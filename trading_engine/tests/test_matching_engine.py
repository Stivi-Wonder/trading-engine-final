"""Tests for the matching algorithm: priority, fills, TIF semantics."""

import pytest

from enums import OrderStatus, OrderType, Side, TimeInForce
from matching_engine import MatchingEngine
from order import Order


@pytest.fixture
def engine():
    return MatchingEngine("BTCUSDT")


def seed(engine):
    """Standard book: asks 30100x1 / 30200x2, bids 29900x1 / 29800x1.5."""
    engine.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100))
    engine.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 2.0, 30_200))
    engine.submit(Order("BTCUSDT", Side.BUY,  OrderType.LIMIT, 1.0, 29_900))
    engine.submit(Order("BTCUSDT", Side.BUY,  OrderType.LIMIT, 1.5, 29_800))


def test_market_buy_consumes_best_ask(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 0.5)
    trades = engine.submit(o)
    assert o.status == OrderStatus.FILLED
    assert len(trades) == 1
    assert trades[0].price == 30_100


def test_market_walks_multiple_levels(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 2.0)
    trades = engine.submit(o)
    assert o.status == OrderStatus.FILLED
    assert [t.price for t in trades] == [30_100, 30_200]
    # VWAP = (30100*1 + 30200*1) / 2
    assert abs(o.average_fill_price - 30_150) < 1e-9


def test_market_rejected_on_empty_book(engine):
    o = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 1.0)
    engine.submit(o)
    assert o.status == OrderStatus.REJECTED


def test_market_partial_fill_cancels_remainder(engine):
    engine.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100))
    o = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 3.0)
    engine.submit(o)
    assert o.status == OrderStatus.CANCELLED
    assert o.filled_quantity == 1.0


def test_limit_rests_when_not_crossing(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 30_000)
    trades = engine.submit(o)
    assert trades == []
    assert o.status == OrderStatus.OPEN
    assert engine.book.best_bid() == 30_000


def test_limit_crosses_partially_then_rests(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 2.0, 30_100)
    trades = engine.submit(o)
    assert len(trades) == 1
    assert o.status == OrderStatus.PARTIALLY_FILLED
    assert o.filled_quantity == 1.0
    assert engine.book.best_bid() == 30_100   # remainder rests as best bid


def test_price_time_priority(engine):
    first  = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100)
    second = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100)
    engine.submit(first)
    engine.submit(second)
    taker = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 1.0)
    trades = engine.submit(taker)
    assert trades[0].sell_order_id == first.order_id   # earlier order fills first
    assert second.status == OrderStatus.OPEN


def test_better_price_beats_earlier_time(engine):
    early_worse = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_200)
    late_better = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100)
    engine.submit(early_worse)
    engine.submit(late_better)
    taker = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 1.0)
    trades = engine.submit(taker)
    assert trades[0].price == 30_100


def test_ioc_cancels_remainder(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 2.0, 30_100,
              time_in_force=TimeInForce.IOC)
    engine.submit(o)
    assert o.filled_quantity == 1.0
    assert o.status == OrderStatus.CANCELLED
    assert engine.book.best_bid() == 29_900   # nothing rested


def test_fok_rejects_unfillable(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 10.0, 30_200,
              time_in_force=TimeInForce.FOK)
    engine.submit(o)
    assert o.status == OrderStatus.REJECTED
    assert o.filled_quantity == 0.0
    # book untouched by the failed FOK
    assert engine.book.best_ask() == 30_100


def test_fok_executes_fully_fillable(engine):
    seed(engine)
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 3.0, 30_200,
              time_in_force=TimeInForce.FOK)
    engine.submit(o)
    assert o.status == OrderStatus.FILLED
    assert o.filled_quantity == 3.0


def test_consumed_levels_are_removed(engine):
    seed(engine)
    engine.submit(Order("BTCUSDT", Side.BUY, OrderType.MARKET, 3.0))  # eat all asks
    assert engine.book.best_ask() is None
    assert len(engine.book.asks) == 0


def test_wrong_symbol_rejected(engine):
    o = Order("ETHUSDT", Side.BUY, OrderType.LIMIT, 1.0, 100.0)
    engine.submit(o)
    assert o.status == OrderStatus.REJECTED


def test_invalid_order_rejected(engine):
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, -1.0, 100.0)
    engine.submit(o)
    assert o.status == OrderStatus.REJECTED


def test_trade_updates_last_price(engine):
    seed(engine)
    engine.submit(Order("BTCUSDT", Side.BUY, OrderType.MARKET, 0.5))
    assert engine.last_price == 30_100


def test_cancel_resting_order(engine):
    o = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100)
    engine.submit(o)
    assert engine.cancel(o.order_id) is True
    assert o.status == OrderStatus.CANCELLED
    assert engine.cancel(o.order_id) is False   # already gone
