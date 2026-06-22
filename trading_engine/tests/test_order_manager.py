"""Tests for stop triggers and the OCO / OTO composite-order cascades."""

import pytest

from enums import OrderStatus, OrderType, Side
from matching_engine import MatchingEngine
from order import OCOOrder, OTOOrder, Order
from order_manager import OrderManager


@pytest.fixture
def mgr():
    engine = MatchingEngine("BTCUSDT")
    return OrderManager(engine)


def test_stop_limit_parks_as_pending(mgr):
    stop = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                 quantity=1.0, stop_price=29_850, price=29_840)
    mgr.submit(stop)
    assert stop.status == OrderStatus.PENDING
    assert stop.order_id in mgr.pending_stops


def test_stop_limit_sell_triggers_on_fall(mgr):
    mgr.submit(Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 29_900))  # bid to hit
    stop = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                 quantity=1.0, stop_price=29_950, price=29_840)
    mgr.submit(stop)
    mgr.on_price_update(29_940)   # below stop -> trigger
    assert stop.status == OrderStatus.FILLED
    assert stop.order_id not in mgr.pending_stops


def test_stop_limit_buy_triggers_on_rise(mgr):
    mgr.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100))  # ask to hit
    stop = Order("BTCUSDT", Side.BUY, OrderType.STOP_LIMIT,
                 quantity=1.0, stop_price=30_050, price=30_150)
    mgr.submit(stop)
    mgr.on_price_update(30_060)   # above stop -> trigger
    assert stop.status == OrderStatus.FILLED


def test_stop_does_not_trigger_early(mgr):
    stop = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                 quantity=1.0, stop_price=29_000, price=28_990)
    mgr.submit(stop)
    mgr.on_price_update(29_500)   # above the sell stop - no trigger
    assert stop.status == OrderStatus.PENDING


def test_pending_stop_can_be_cancelled(mgr):
    stop = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                 quantity=1.0, stop_price=29_000, price=28_990)
    mgr.submit(stop)
    assert mgr.cancel(stop.order_id) is True
    assert stop.status == OrderStatus.CANCELLED
    mgr.on_price_update(28_000)   # would have triggered - must stay cancelled
    assert stop.status == OrderStatus.CANCELLED


def test_oco_limit_fill_cancels_stop(mgr):
    tp = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 0.5, 31_000)
    sl = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
               quantity=0.5, stop_price=29_500, price=29_490)
    mgr.submit_oco(OCOOrder(limit_order=tp, stop_order=sl))
    assert tp.status == OrderStatus.OPEN
    assert sl.status == OrderStatus.PENDING
    # Fill the take-profit leg
    mgr.submit(Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 0.5, 31_000))
    assert tp.status == OrderStatus.FILLED
    assert sl.status == OrderStatus.CANCELLED


def test_oco_partial_fill_cancels_sibling(mgr):
    tp = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 31_000)
    sl = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
               quantity=1.0, stop_price=29_500, price=29_490)
    mgr.submit_oco(OCOOrder(limit_order=tp, stop_order=sl))
    mgr.submit(Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 0.2, 31_000))  # partial
    assert tp.status == OrderStatus.PARTIALLY_FILLED
    assert sl.status == OrderStatus.CANCELLED   # any execution cancels the sibling


def test_oco_stop_trigger_cancels_limit(mgr):
    mgr.submit(Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 29_495))  # bid for the stop
    tp = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 31_000)
    sl = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
               quantity=1.0, stop_price=29_500, price=29_490)
    mgr.submit_oco(OCOOrder(limit_order=tp, stop_order=sl))
    mgr.on_price_update(29_500)   # trigger the stop leg
    assert sl.status == OrderStatus.FILLED
    assert tp.status == OrderStatus.CANCELLED


def test_oto_activates_secondary_when_primary_fills(mgr):
    primary   = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 0.5, 30_000)
    secondary = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                      quantity=0.5, stop_price=29_500, price=29_490)
    mgr.submit_oto(OTOOrder(primary_order=primary, secondary_order=secondary))
    assert secondary.status == OrderStatus.PENDING
    # Fill the primary
    mgr.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 0.5, 30_000))
    assert primary.status == OrderStatus.FILLED
    # Secondary is now an armed pending stop
    assert secondary.order_id in mgr.pending_stops


def test_oto_secondary_stays_pending_on_partial_primary(mgr):
    primary   = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 30_000)
    secondary = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT,
                      quantity=1.0, stop_price=29_500, price=29_490)
    mgr.submit_oto(OTOOrder(primary_order=primary, secondary_order=secondary))
    mgr.submit(Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 0.4, 30_000))  # partial
    assert primary.status == OrderStatus.PARTIALLY_FILLED
    assert secondary.order_id not in mgr.pending_stops   # not armed yet


def test_liquidation_cascade_chain(mgr):
    """Stop -> trigger -> fill -> next stop: the playbook's domino scenario."""
    # Deep bid ladder
    for i in range(1, 9):
        mgr.submit(Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 60_000 - i * 10))
    # Two stop clusters with aggressive limit prices. s1 is sized to eat five
    # bid levels (59_990 ... 59_950) so its own fills drag last_price down
    # through s2's trigger - the cascade is endogenous.
    s1 = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT, quantity=5.0,
               stop_price=59_980, price=59_900)
    s2 = Order("BTCUSDT", Side.SELL, OrderType.STOP_LIMIT, quantity=2.0,
               stop_price=59_950, price=59_870)
    mgr.submit(s1)
    mgr.submit(s2)
    # One tick pushes price through the first stop; its fills push through the second
    mgr.on_price_update(59_975)
    assert s1.status == OrderStatus.FILLED
    # s1's fills moved last_price to 59_950; the next tick fires the second cluster
    mgr.on_price_update(mgr.engine.last_price)
    assert s2.status == OrderStatus.FILLED


def test_open_orders_excludes_terminal(mgr):
    resting = Order("BTCUSDT", Side.SELL, OrderType.LIMIT, 1.0, 30_100)
    mgr.submit(resting)
    filled_taker = Order("BTCUSDT", Side.BUY, OrderType.MARKET, 1.0)
    mgr.submit(filled_taker)
    ids = {o.order_id for o in mgr.open_orders()}
    assert resting.order_id not in ids
    assert filled_taker.order_id not in ids
