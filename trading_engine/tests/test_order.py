"""Unit tests for the Order / Trade dataclasses."""

from enums import OrderStatus, OrderType, Side, TimeInForce
from order import Order, Trade


def make_trade(price: float, qty: float) -> Trade:
    return Trade(
        trade_id="TRD-TEST", symbol="BTCUSDT", price=price, quantity=qty,
        buy_order_id="B", sell_order_id="S", timestamp=0, aggressor_side=Side.BUY,
    )


def test_order_defaults():
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 100.0)
    assert o.status == OrderStatus.CREATED
    assert o.filled_quantity == 0.0
    assert o.remaining_quantity == 1.0
    assert o.time_in_force == TimeInForce.GTC
    assert o.order_id.startswith("ORD-")


def test_order_validation():
    assert Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 0.0, 100.0).validate() is not None
    assert Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, None).validate() is not None
    assert Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, -5.0).validate() is not None
    assert Order("BTCUSDT", Side.BUY, OrderType.STOP_LIMIT, 1.0, 100.0).validate() is not None  # no stop
    assert Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 100.0).validate() is None
    assert Order("BTCUSDT", Side.BUY, OrderType.MARKET, 1.0).validate() is None


def test_apply_fill_partial_then_full():
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 100.0)
    o.apply_fill(make_trade(100.0, 0.4))
    assert o.status == OrderStatus.PARTIALLY_FILLED
    assert o.remaining_quantity == 0.6
    o.apply_fill(make_trade(102.0, 0.6))
    assert o.status == OrderStatus.FILLED
    # VWAP: (100*0.4 + 102*0.6) / 1.0
    assert abs(o.average_fill_price - 101.2) < 1e-9


def test_is_active_and_terminal():
    o = Order("BTCUSDT", Side.BUY, OrderType.LIMIT, 1.0, 100.0)
    o.status = OrderStatus.OPEN
    assert o.is_active and not o.is_terminal
    o.status = OrderStatus.CANCELLED
    assert o.is_terminal and not o.is_active
