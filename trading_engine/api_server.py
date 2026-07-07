"""
api_server.py
-------------
FastAPI bridge between the React dashboard and the trading engine.

This is a market-microstructure simulator: the order book starts empty, users
place orders, and the matching engine processes crossings. There are no
accounts, no balances, and no live exchange connectivity. The only optional
network call is a one-time startup fetch of real reference prices so the
simulation starts at a realistic level (it degrades gracefully when offline,
and can be skipped entirely with TRADING_SIM_OFFLINE=1).

Symbol routing: one StreamController per symbol. All endpoints and WebSockets
route by the {symbol} path parameter to the correct controller.

Endpoints
~~~~~~~~~
  GET    /api/status                 - backend health
  GET    /api/price/{symbol}         - current simulator reference price
  POST   /api/orders                 - submit an order (MARKET/LIMIT/STOP_LIMIT/OCO/OTO)
  DELETE /api/orders/{id}            - cancel an order
  GET    /api/orders/{symbol}        - open orders for a symbol
  GET    /api/trades/{symbol}        - executed sim trades for a symbol
  GET    /api/orderbook/{symbol}     - depth snapshot
  GET    /api/candles/{symbol}       - candle series (base + sim trade overlay)
  POST   /api/seed/{symbol}          - seed bids/asks around the reference price
  DELETE /api/book/{symbol}          - reset the order book and sim trade history

WebSockets
~~~~~~~~~~
  WS /ws/prices/{symbol}            - live price ticks (~1 s)
  WS /ws/orderbook/{symbol}         - live depth snapshot (~1 s)
  WS /ws/trades/{symbol}            - new sim trades as they happen (~0.3 s)
  WS /ws/candles/{symbol}           - sim candle updates (~0.5 s)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Optional

import aiohttp
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from enums import OrderStatus, OrderType, Side, TimeInForce
from order import OCOOrder, OTOOrder, Order
from order_book import OrderBook
from stream_controller import StreamController
from utils import setup_logger
from db import init_db, save_trade, get_trades

logger = setup_logger("api_server")

app = FastAPI(title="Order Book Microstructure Simulator API", version="4.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,   # "*" + credentials is an invalid combination
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------- symbol routing
# One StreamController (engine + order manager + price feed) per symbol.
SUPPORTED_SYMBOLS = {"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"}

# Public REST used ONCE at startup for a realistic starting price (optional).
BINANCE_REST = "https://api.binance.com"

# Tick size, default seed quantity, and fallback start price per symbol
SYMBOL_META = {
    "BTCUSDT": {"tick": 10.0,  "qty": 0.5,  "start": 60_000.0},
    "ETHUSDT": {"tick":  1.0,  "qty": 2.0,  "start":  3_000.0},
    "BNBUSDT": {"tick":  0.5,  "qty": 10.0, "start":    600.0},
    "SOLUSDT": {"tick":  0.1,  "qty": 20.0, "start":    150.0},
}

# Per-symbol controller registry
_controllers: dict[str, StreamController] = {}


def get_ctrl(symbol: str) -> StreamController:
    """Return (creating if needed) the StreamController for this symbol."""
    symbol = symbol.upper()
    if symbol not in SUPPORTED_SYMBOLS:
        raise HTTPException(status_code=404, detail=f"Unknown symbol: {symbol}")
    if symbol not in _controllers:
        ctrl = StreamController(symbol)
        ctrl._mock_price = SYMBOL_META[symbol]["start"]
        ctrl.start()
        _controllers[symbol] = ctrl
    return _controllers[symbol]


# ================================================================ startup
@app.on_event("startup")
async def startup() -> None:
    """
    Pre-create all symbol controllers. Optionally seed them with real reference
    prices (one public REST call per symbol) so the simulation starts at a
    realistic level. Fully offline-safe: failures fall back to SYMBOL_META
    start prices, and TRADING_SIM_OFFLINE=1 skips the network entirely.
    """
    init_db()
    offline = os.getenv("TRADING_SIM_OFFLINE", "0") == "1"

    async def init_symbol(session: Optional[aiohttp.ClientSession], sym: str) -> None:
        ctrl = get_ctrl(sym)
        if session is not None:
            try:
                async with session.get(
                    f"{BINANCE_REST}/api/v3/ticker/price",
                    params={"symbol": sym},
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as resp:
                    data = await resp.json()
                price = float(data["price"])
                with ctrl.lock:
                    ctrl._mock_price = price
                    ctrl.price_history.append((time.time(), price))
                logger.info("Initialized %s at %.4f", sym, price)
            except Exception as exc:
                logger.warning("No reference price for %s (%s) - using default", sym, exc)
        # Candle base: prefer real Binance klines, fall back to the mock
        # random-walk generator if the fetch fails or we're offline.
        if session is not None:
            fetched = await ctrl.fetch_real_candles(session)
            if not fetched:
                ctrl.generate_mock_candles()
        else:
            ctrl.generate_mock_candles()   # offline mode

    if offline:
        for sym in SUPPORTED_SYMBOLS:
            await init_symbol(None, sym)
        return

    async with aiohttp.ClientSession() as session:
        await asyncio.gather(*(init_symbol(session, s) for s in SUPPORTED_SYMBOLS))


# ================================================================ helpers
def order_to_dict(o: Order, *, group_label: Optional[str] = None,
                  pending: bool = False) -> dict:
    return {
        "id":             o.order_id,
        "sym":            o.symbol,
        "side":           o.side.value,
        "type":           o.order_type.value,
        "qty":            o.quantity,
        "filled":         o.filled_quantity,
        "price":          o.price or 0,
        "stop":           o.stop_price,
        "status":         o.status.value,
        "tif":            o.time_in_force.value,
        "ts":             o.timestamp,
        "avg_fill_price": o.average_fill_price,
        # OCO/OTO grouping so the UI can show both legs as linked
        "group_label":    group_label,
        # True for STOP_LIMIT legs parked waiting to trigger (not yet on the book)
        "pending":        pending,
    }


def group_label_for(mgr, o: Order) -> Optional[str]:
    """Return 'OCO'/'OTO' if this order is a leg of a composite group, else None."""
    if o.parent_id:
        if o.parent_id.startswith("OCO"):
            return "OCO"
        if o.parent_id.startswith("OTO"):
            return "OTO"
    # OTO primary leg has no parent_id; it is the key in oto_groups
    if o.order_id in mgr.oto_groups:
        return "OTO"
    return None


def trade_to_dict(t) -> dict:
    return {
        "id":    t.trade_id,
        "sym":   t.symbol,
        "side":  t.aggressor_side.value,
        "qty":   t.quantity,
        "price": t.price,
        "ts":    t.timestamp,
    }


# ================================================================ request models
class OrderRequest(BaseModel):
    symbol: str
    side: str
    type: str
    quantity: float
    price: Optional[float] = None
    stopPrice: Optional[float] = None
    stopLimitPrice: Optional[float] = None
    timeInForce: str = "GTC"


class SeedRequest(BaseModel):
    levels: int = 5
    qty: Optional[float] = None    # per-level size; defaults to SYMBOL_META


# ================================================================ REST endpoints
@app.get("/api/status")
def get_status():
    """Backend health - shows all active symbol controllers."""
    return {
        "connected": True,
        "mode":      "SIM",
        "streaming": any(c.is_running for c in _controllers.values()),
        "symbols":   sorted(SUPPORTED_SYMBOLS),
    }


@app.get("/api/price/{symbol}")
def get_price(symbol: str):
    """Return the simulator's current reference price (no network call)."""
    ctrl = get_ctrl(symbol.upper())
    price = ctrl.last_price if ctrl.last_price is not None else ctrl._mock_price
    if price is None:
        raise HTTPException(503, "Price unavailable")
    return {"symbol": symbol.upper(), "price": price}


@app.post("/api/orders")
def submit_order(req: OrderRequest):
    """
    Submit an order to the symbol-specific matching engine.
    No balance validation - any size is accepted (microstructure simulator).
    Returns 404 for unknown symbols, 400 for bad enum values,
    422 for orders the engine itself rejects (e.g. no liquidity for market orders).
    """
    try:
        side  = Side(req.side.upper())
        otype = OrderType(req.type.upper())
        tif   = TimeInForce(req.timeInForce.upper())
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    # Symbol routing - get the correct engine
    ctrl = get_ctrl(req.symbol.upper())

    with ctrl.lock:
        # ---- OCO ----
        if otype == OrderType.OCO:
            if req.price is None or req.stopPrice is None:
                raise HTTPException(400, "OCO requires price (take-profit) and stopPrice (stop trigger)")
            stop_limit = req.stopLimitPrice or req.stopPrice
            limit_leg  = Order(req.symbol, side, OrderType.LIMIT,
                               req.quantity, price=req.price)
            stop_leg   = Order(req.symbol, side, OrderType.STOP_LIMIT,
                               req.quantity, price=stop_limit, stop_price=req.stopPrice)
            oco = OCOOrder(limit_order=limit_leg, stop_order=stop_leg)
            ctrl.manager.submit_oco(oco)
            return {"id": oco.oco_id, "type": "OCO",
                    "legs": [order_to_dict(limit_leg, group_label="OCO"),
                             order_to_dict(stop_leg, group_label="OCO", pending=True)]}

        # ---- OTO ----
        if otype == OrderType.OTO:
            if req.price is None or req.stopPrice is None:
                raise HTTPException(400, "OTO requires price (primary limit) and stopPrice (secondary stop)")
            other_side = Side.SELL if side == Side.BUY else Side.BUY
            primary    = Order(req.symbol, side, OrderType.LIMIT,
                               req.quantity, price=req.price)
            secondary  = Order(req.symbol, other_side, OrderType.STOP_LIMIT,
                               req.quantity, price=req.stopPrice, stop_price=req.stopPrice)
            oto = OTOOrder(primary_order=primary, secondary_order=secondary)
            ctrl.manager.submit_oto(oto)
            return {"id": oto.oto_id, "type": "OTO",
                    "legs": [order_to_dict(primary, group_label="OTO"),
                             order_to_dict(secondary, group_label="OTO", pending=True)]}

        # ---- MARKET / LIMIT / STOP_LIMIT ----
        order = Order(
            symbol=req.symbol,
            side=side,
            order_type=otype,
            quantity=req.quantity,
            price=req.price,
            stop_price=req.stopPrice,
            time_in_force=tif,
        )
        ctrl.manager.submit(order)

    if order.status == OrderStatus.REJECTED:
        raise HTTPException(422, f"Order rejected - {order.order_id} (no liquidity or invalid params)")

    return order_to_dict(order)


@app.delete("/api/orders/{order_id}")
def cancel_order(order_id: str):
    """Cancel an open or pending order. Searches all symbol controllers."""
    for ctrl in _controllers.values():
        with ctrl.lock:
            order = ctrl.manager.get_order(order_id)
            if order is not None:
                ok = ctrl.manager.cancel(order_id)
                if ok:
                    return {"id": order_id, "status": "CANCELLED"}
                raise HTTPException(422, f"Cannot cancel order {order_id}")
    raise HTTPException(404, f"Order not found: {order_id}")


@app.get("/api/orders/{symbol}")
def open_orders(symbol: str):
    """
    List open orders for a symbol — active book orders *and* pending STOP_LIMIT
    legs (e.g. the protective leg of an OCO/OTO) waiting to trigger. Pending stops
    are flagged with ``pending: true`` and tagged with their OCO/OTO group_label.
    """
    sym = symbol.upper()
    ctrl = get_ctrl(symbol)
    with ctrl.lock:
        mgr = ctrl.manager
        pending_ids = set(mgr.pending_stops.keys())

        result, seen = [], set()
        # Active book orders (open_orders() also includes PENDING-status orders).
        for o in mgr.open_orders():
            if o.symbol != sym:
                continue
            seen.add(o.order_id)
            is_pending = o.order_id in pending_ids or o.status == OrderStatus.PENDING
            result.append(order_to_dict(o, group_label=group_label_for(mgr, o),
                                        pending=is_pending))
        # Defensive: include any parked stop not already returned above.
        for o in mgr.pending_stops.values():
            if o.symbol != sym or o.order_id in seen:
                continue
            result.append(order_to_dict(o, group_label=group_label_for(mgr, o),
                                        pending=True))
        return result


@app.get("/api/trades/{symbol}")
def trades(symbol: str, limit: int = 200):
    """List executed simulator trades for a symbol, newest first (capped)."""
    get_ctrl(symbol)  # validates symbol / starts controller if needed
    rows = get_trades(symbol, limit)

    return [
        {
            "id": row["trade_id"],
            "sym": row["symbol"],
            "side": row["aggressor_side"],
            "qty": row["quantity"],
            "price": row["price"],
            "ts": row["timestamp"],
        }
        for row in rows
    ]


@app.get("/api/orderbook/{symbol}")
def orderbook(symbol: str):
    """Return a depth snapshot of the order book."""
    ctrl = get_ctrl(symbol)
    with ctrl.lock:
        return ctrl.engine.book.snapshot(depth=50)


@app.get("/api/candles/{symbol}")
def candles(symbol: str):
    """
    Candle series for the chart: the generated base with simulator trade
    candles overlaid on top. Ensures a base exists on first access (or after
    a reset), so the chart is never empty.
    """
    ctrl = get_ctrl(symbol)
    if not ctrl.base_candles():
        ctrl.generate_mock_candles()
    return ctrl.get_candles()


@app.post("/api/seed/{symbol}")
def seed_liquidity(symbol: str, req: SeedRequest = SeedRequest()):
    """
    Seed the order book with resting bids/asks around the current reference
    price - this is the simulator's "market maker" knob. Level spacing is
    calibrated per symbol; per-level quantity is configurable per request so
    scenarios can run with deep or thin books.
    """
    ctrl = get_ctrl(symbol)
    meta = SYMBOL_META.get(symbol.upper(), {"tick": 1.0, "qty": 1.0})
    tick = meta["tick"]
    qty  = req.qty if (req.qty and req.qty > 0) else meta["qty"]

    with ctrl.lock:
        # Anchor the seed to the *current* spread, not last_price. If we used a
        # drifted last_price, new bids could land above existing asks (or asks
        # below existing bids) and cross — producing instant phantom trades on
        # every re-seed. Reading top-of-book guarantees new levels rest OUTSIDE
        # the spread no matter how many times seed is called.
        snap = ctrl.engine.book.snapshot(depth=1)
        has_both = bool(snap["bids"]) and bool(snap["asks"])

        if has_both:
            best_bid = snap["bids"][0][0]
            best_ask = snap["asks"][0][0]
            base_bid = best_bid - tick   # first new bid sits one tick below best bid
            base_ask = best_ask + tick   # first new ask sits one tick above best ask
            for i in range(1, req.levels + 1):
                ctrl.manager.submit(Order(symbol, Side.BUY,  OrderType.LIMIT, qty, base_bid - (i - 1) * tick))
                ctrl.manager.submit(Order(symbol, Side.SELL, OrderType.LIMIT, qty, base_ask + (i - 1) * tick))
            base = {"bid": base_bid, "ask": base_ask}
        else:
            # Empty (or one-sided) book — first seed, nothing to cross with.
            base = ctrl.last_price or ctrl._mock_price
            for i in range(1, req.levels + 1):
                ctrl.manager.submit(Order(symbol, Side.BUY,  OrderType.LIMIT, qty, base - i * tick))
                ctrl.manager.submit(Order(symbol, Side.SELL, OrderType.LIMIT, qty, base + i * tick))

    return {"seeded": True, "levels": req.levels, "qty": qty, "base": base, "symbol": symbol}


@app.delete("/api/book/{symbol}")
def reset_book(symbol: str):
    """
    Reset the simulator for a symbol: clear the order book, sim trades, and sim
    candles, then regenerate the candle base.
    """
    ctrl = get_ctrl(symbol)
    with ctrl.lock:
        ctrl.engine.book         = OrderBook(symbol)
        ctrl.engine.trades.clear()
        ctrl.engine.last_price   = None
        ctrl._candles.clear()
        ctrl._historical_candles = {}
        # Clear the order manager's registry to avoid ghost open orders
        ctrl.manager.orders.clear()
        ctrl.manager.pending_stops.clear()
        ctrl.manager.oco_groups.clear()
        ctrl.manager.oto_groups.clear()
    ctrl.generate_mock_candles()
    return {"reset": True, "symbol": symbol}


# ================================================================ WebSockets
@app.websocket("/ws/prices/{symbol}")
async def price_stream(ws: WebSocket, symbol: str):
    """Push the latest simulator price ~1/s."""
    await ws.accept()
    try:
        ctrl = get_ctrl(symbol)
    except HTTPException:
        await ws.close(code=4004)
        return
    try:
        while True:
            price = ctrl.last_price
            if price is not None:
                await ws.send_text(json.dumps({"symbol": symbol, "price": price}))
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/orderbook/{symbol}")
async def orderbook_stream(ws: WebSocket, symbol: str):
    """Push order book depth snapshot ~1/s."""
    await ws.accept()
    try:
        ctrl = get_ctrl(symbol)
    except HTTPException:
        await ws.close(code=4004)
        return
    try:
        while True:
            with ctrl.lock:
                snap = ctrl.engine.book.snapshot(depth=50)
            await ws.send_text(json.dumps(snap))
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/trades/{symbol}")
async def trade_stream(ws: WebSocket, symbol: str):
    """Push new simulator trades incrementally (~0.3 s poll)."""
    await ws.accept()
    try:
        ctrl = get_ctrl(symbol)
    except HTTPException:
        await ws.close(code=4004)
        return
    last_count = 0
    try:
        while True:
            with ctrl.lock:
                all_t = ctrl.engine.trades
                # The trade list shrinks after a book reset - resync the cursor
                # so new trades keep flowing (this was a real bug).
                if len(all_t) < last_count:
                    last_count = len(all_t)
                if len(all_t) > last_count:
                    new_t = [trade_to_dict(t) for t in all_t[last_count:]]
                    last_count = len(all_t)
                    await ws.send_text(json.dumps(new_t))
            await asyncio.sleep(0.3)
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/candles/{symbol}")
async def candle_stream(ws: WebSocket, symbol: str):
    """
    Push sim candles whenever they change (~0.5 s poll).
    Detects changes by watching both candle count and the latest close price -
    so the chart updates in real time as market orders walk the book.
    """
    await ws.accept()
    try:
        ctrl = get_ctrl(symbol)
    except HTTPException:
        await ws.close(code=4004)
        return
    last_state = (0, 0.0)   # (candle count, latest close)
    try:
        while True:
            candle_list = ctrl.get_candles()
            close = candle_list[-1]["close"] if candle_list else 0.0
            state = (len(candle_list), close)
            if state != last_state:
                last_state = state
                await ws.send_text(json.dumps(candle_list))
            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        pass


# ---------------------------------------------------------------- shutdown
@app.on_event("shutdown")
def _shutdown():
    for ctrl in _controllers.values():
        ctrl.stop()
