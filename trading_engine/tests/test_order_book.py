"""Unit tests for the price-time priority order book."""

from enums import OrderType, Side
from order import Order
from order_book import OrderBook


def lim(side, qty, price):
    return Order("BTCUSDT", side, OrderType.LIMIT, qty, price)


def test_best_bid_and_ask():
    book = OrderBook("BTCUSDT")
    book.add_order(lim(Side.BUY, 1.0, 29_900))
    book.add_order(lim(Side.BUY, 1.0, 29_800))
    book.add_order(lim(Side.SELL, 1.0, 30_100))
    book.add_order(lim(Side.SELL, 1.0, 30_200))
    assert book.best_bid() == 29_900
    assert book.best_ask() == 30_100
    assert book.spread() == 200
    assert book.mid_price() == 30_000


def test_fifo_within_price_level():
    book = OrderBook("BTCUSDT")
    first  = lim(Side.BUY, 1.0, 100.0)
    second = lim(Side.BUY, 1.0, 100.0)
    book.add_order(first)
    book.add_order(second)
    queue = book.bids[100.0]
    assert queue[0] is first and queue[1] is second


def test_cancel_removes_order():
    book = OrderBook("BTCUSDT")
    o = lim(Side.SELL, 1.0, 30_100)
    book.add_order(o)
    cancelled = book.cancel_order(o.order_id)
    assert cancelled is o
    assert book.best_ask() is None
    assert book.cancel_order("nonexistent") is None


def test_cancel_removes_empty_level():
    book = OrderBook("BTCUSDT")
    a, b = lim(Side.BUY, 1.0, 100.0), lim(Side.BUY, 1.0, 99.0)
    book.add_order(a)
    book.add_order(b)
    book.cancel_order(a.order_id)
    assert book.best_bid() == 99.0
    assert 100.0 not in book.bids


def test_snapshot():
    book = OrderBook("BTCUSDT")
    book.add_order(lim(Side.BUY, 1.0, 100.0))
    book.add_order(lim(Side.BUY, 0.5, 100.0))
    book.add_order(lim(Side.SELL, 2.0, 101.0))
    snap = book.snapshot(depth=5)
    assert snap["bids"] == [[100.0, 1.5]]
    assert snap["asks"] == [[101.0, 2.0]]
