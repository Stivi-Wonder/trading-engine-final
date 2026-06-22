"""
API-level tests via FastAPI's TestClient.

TRADING_SIM_OFFLINE=1 is set before importing the server so startup never
touches the network — the suite runs fully offline.
"""

import os

os.environ["TRADING_SIM_OFFLINE"] = "1"

import pytest
from fastapi.testclient import TestClient

import api_server
from api_server import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        # Fresh book per test for the primary symbol
        c.delete("/api/book/BTCUSDT")
        yield c


def seed(client, symbol="BTCUSDT", levels=5, qty=None):
    body = {"levels": levels}
    if qty is not None:
        body["qty"] = qty
    r = client.post(f"/api/seed/{symbol}", json=body)
    assert r.status_code == 200
    return r.json()


def test_status(client):
    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["connected"] is True
    assert "BTCUSDT" in data["symbols"]


def test_unknown_symbol_404(client):
    assert client.get("/api/orderbook/DOGEUSDT").status_code == 404
    assert client.get("/api/price/DOGEUSDT").status_code == 404


def test_bad_enum_400(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "HOLD", "type": "LIMIT", "quantity": 1, "price": 100,
    })
    assert r.status_code == 400


def test_market_order_no_liquidity_422(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": 1,
    })
    assert r.status_code == 422


def test_seed_creates_bid_and_ask_levels(client):
    seed(client, levels=5)
    book = client.get("/api/orderbook/BTCUSDT").json()
    assert len(book["bids"]) == 5
    assert len(book["asks"]) == 5
    assert book["bids"][0][0] > book["bids"][-1][0]      # descending bids
    assert book["asks"][0][0] < book["asks"][-1][0]      # ascending asks


def test_seed_respects_custom_qty(client):
    seed(client, levels=3, qty=2.5)
    book = client.get("/api/orderbook/BTCUSDT").json()
    assert all(abs(q - 2.5) < 1e-9 for _, q in book["bids"])


def test_limit_rests_and_appears_in_open_orders(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT",
        "quantity": 0.5, "price": 1_000.0,
    })
    assert r.status_code == 200
    oid = r.json()["id"]
    open_orders = client.get("/api/orders/BTCUSDT").json()
    assert any(o["id"] == oid for o in open_orders)


def test_market_order_walks_book_and_records_trades(client):
    seed(client, levels=5)
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": 1.2,
    })
    assert r.status_code == 200
    assert r.json()["status"] == "FILLED"
    trades = client.get("/api/trades/BTCUSDT").json()
    assert len(trades) >= 2          # walked at least two levels (0.5/level)


def test_cancel_order(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "SELL", "type": "LIMIT",
        "quantity": 0.5, "price": 999_999.0,
    })
    oid = r.json()["id"]
    assert client.delete(f"/api/orders/{oid}").status_code == 200
    # Double-cancel: the order is still known to the registry but terminal -> 422
    assert client.delete(f"/api/orders/{oid}").status_code == 422
    # A truly unknown id -> 404
    assert client.delete("/api/orders/ORD-DOESNOTEXIST").status_code == 404


def test_oco_submission_returns_both_legs(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "SELL", "type": "OCO", "quantity": 0.5,
        "price": 999_999.0, "stopPrice": 1.0, "stopLimitPrice": 0.9,
    })
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "OCO"
    assert len(data["legs"]) == 2
    statuses = {leg["status"] for leg in data["legs"]}
    assert "OPEN" in statuses and "PENDING" in statuses


def test_oto_submission_returns_both_legs(client):
    r = client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "BUY", "type": "OTO", "quantity": 0.5,
        "price": 1_000.0, "stopPrice": 900.0,
    })
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "OTO"
    assert len(data["legs"]) == 2


def test_each_symbol_has_separate_book(client):
    seed(client, symbol="BTCUSDT", levels=3)
    client.delete("/api/book/ETHUSDT")
    eth_book = client.get("/api/orderbook/ETHUSDT").json()
    btc_book = client.get("/api/orderbook/BTCUSDT").json()
    assert len(btc_book["bids"]) == 3
    assert len(eth_book["bids"]) == 0


def test_reset_clears_everything(client):
    seed(client, levels=5)
    client.post("/api/orders", json={
        "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": 0.5,
    })
    client.delete("/api/book/BTCUSDT")
    assert client.get("/api/orderbook/BTCUSDT").json()["bids"] == []
    assert client.get("/api/trades/BTCUSDT").json() == []
    assert client.get("/api/orders/BTCUSDT").json() == []


def test_candles_never_empty(client):
    candles = client.get("/api/candles/BTCUSDT").json()
    assert len(candles) > 0
    assert {"time", "open", "high", "low", "close", "volume"} <= set(candles[0])


def test_trades_endpoint_is_capped(client):
    seed(client, levels=2, qty=0.05)
    r = client.get("/api/trades/BTCUSDT", params={"limit": 1})
    assert len(r.json()) <= 1
