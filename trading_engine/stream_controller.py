"""
stream_controller.py
--------------------
Owns the matching engine, order manager, and the background price feed for one
symbol. This is a pure market-microstructure simulator: there is no account,
no balance tracking, and no external exchange connectivity.

Price feed
~~~~~~~~~~
A random-walk "reference price" ticks twice per second. The walk is anchored to
the last traded price, so executed simulator trades (market impact) move the
feed — a large market order that walks the book visibly pushes the price.

Candle generation
~~~~~~~~~~~~~~~~~
Every simulator trade updates the OHLC bucket for the current 1-minute window.
A generated mock candle base is stored in _historical_candles and merged with
sim-trade candles in get_candles(), so the chart is never empty.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

import aiohttp

from matching_engine import MatchingEngine
from order import Trade
from order_manager import OrderManager
from db import save_trade

logger = logging.getLogger(__name__)


class StreamController:
    """Owns the engine, the order manager, and a background price-feed thread."""

    CANDLE_INTERVAL_MS = 10_000  # 10-second candles

    def __init__(self, symbol: str):
        self.symbol = symbol

        # Core engine — no account, no balance restrictions
        self.engine  = MatchingEngine(symbol=symbol)
        self.manager = OrderManager(self.engine)

        self.lock = threading.Lock()

        # Rolling price history for the price WebSocket
        self.price_history: Deque[Tuple[float, float]] = deque(maxlen=500)

        # Sim-trade OHLC candles — keyed by bucket start timestamp (ms)
        self._candles: Dict[int, dict] = {}

        # Generated base candles — keyed by open time in seconds
        self._historical_candles: Dict[int, dict] = {}

        # Hook the engine trade callback so every fill updates BOTH the candle
        # and the simulator's last price. Updating the price here is what makes
        # market impact visible: a large order that walks the book pushes the
        # last traded price (and therefore the price feed / chart) up or down.
        _original = self.engine._trade_callback
        def _combined(trade: Trade, taker, maker):
            self._on_trade_candle(trade)
            self._on_trade_price(trade)
            save_trade(trade)
            if _original:
                _original(trade, taker, maker)
        self.engine._trade_callback = _combined

        self._thread: Optional[threading.Thread] = None
        self._stop_flag = threading.Event()
        self.status: str = "idle"
        self._mock_price: float = 30_000.0   # overwritten at startup if a reference price is available

    # ------------------------------------------------------------------ candle logic
    def _on_trade_candle(self, trade: Trade) -> None:
        """
        Update the OHLC candle for the 1-minute bucket that this trade falls in.

        Candle update (market impact):
          open   — first trade price in the bucket
          high   — highest trade price (large buy pushes this up)
          low    — lowest trade price  (large sell pushes this down)
          close  — most recent trade price
          volume — cumulative quantity
        """
        bucket_ms = (trade.timestamp // self.CANDLE_INTERVAL_MS) * self.CANDLE_INTERVAL_MS
        if bucket_ms not in self._candles:
            self._candles[bucket_ms] = {
                "time":   bucket_ms // 1000,  # seconds for lightweight-charts
                "open":   trade.price,
                "high":   trade.price,
                "low":    trade.price,
                "close":  trade.price,
                "volume": 0.0,
            }
        c = self._candles[bucket_ms]
        c["high"]   = max(c["high"],  trade.price)
        c["low"]    = min(c["low"],   trade.price)
        c["close"]  = trade.price
        c["volume"] += trade.quantity

    def _on_trade_price(self, trade: Trade) -> None:
        """
        Market impact: feed the executed trade price back into the price feed so
        the simulator's displayed last price reflects orders walking the book.

        We also reset the random-walk anchor to the trade price so the walk
        continues from where the order moved the market instead of snapping
        back. Called from inside the engine trade callback, which already runs
        under the caller's lock — so we do NOT re-acquire self.lock here
        (threading.Lock is non-reentrant and that would deadlock).
        """
        self._mock_price = trade.price
        self.price_history.append((time.time(), trade.price))

    # ------------------------------------------------------------------ real candle base
    async def fetch_real_candles(self, session: aiohttp.ClientSession) -> bool:
        """
        Fetch 120 real 1-minute klines from Binance public REST API.
        Returns True on success, False on any failure (falls back to mock).
        No API key required — this is a public endpoint.
        """
        try:
            url = "https://api.binance.com/api/v3/klines"
            params = {"symbol": self.symbol, "interval": "1m", "limit": 120}
            async with session.get(url, params=params,
                                   timeout=aiohttp.ClientTimeout(total=5)) as resp:
                data = await resp.json()
            candles = {}
            for k in data:
                t = int(k[0]) // 1000   # open time ms → seconds
                candles[t] = {
                    "time":   t,
                    "open":   float(k[1]),
                    "high":   float(k[2]),
                    "low":    float(k[3]),
                    "close":  float(k[4]),
                    "volume": float(k[5]),
                }
            if candles:
                with self.lock:
                    self._historical_candles = candles
                    # Anchor the random walk to the last real close price
                    last_close = sorted(candles.values(),
                                        key=lambda c: c["time"])[-1]["close"]
                    self._mock_price = last_close
                    self.price_history.append((time.time(), last_close))
                return True
        except Exception as exc:
            logger.warning("Could not fetch real klines for %s: %s — using mock",
                           self.symbol, exc)
        return False

    # ------------------------------------------------------------------ mock candle base
    def generate_mock_candles(self, count: int = 120) -> None:
        """
        Build an initial OHLC candle base via a random walk around the current
        reference price, so the chart always has data with no external
        connection. Sim trades overlay on top of these in get_candles().
        """
        interval_sec = self.CANDLE_INTERVAL_MS // 1000
        now = int(time.time())
        start = (now // interval_sec) * interval_sec - (count - 1) * interval_sec
        # Anchor the regenerated base to the *current live price* (price_history
        # is not cleared on reset) so a reset preserves where the price is now,
        # instead of snapping back to a stale _mock_price. Falls back to
        # _mock_price only before the first price tick exists.
        price = self.last_price if self.last_price is not None else (self._mock_price or 100.0)
        candles: Dict[int, dict] = {}
        for i in range(count):
            t = start + i * interval_sec
            open_p  = price
            close_p = max(0.01, price + random.uniform(-0.0015, 0.0015) * price)
            high_p  = max(open_p, close_p) * (1 + random.uniform(0, 0.0008))
            low_p   = min(open_p, close_p) * (1 - random.uniform(0, 0.0008))
            candles[t] = {
                "time":   t,
                "open":   round(open_p, 2),
                "high":   round(high_p, 2),
                "low":    round(low_p, 2),
                "close":  round(close_p, 2),
                "volume": round(random.uniform(0.5, 5.0), 4),
            }
            price = close_p
        with self.lock:
            self._historical_candles = candles
            self._mock_price = price
            self.price_history.append((time.time(), price))

    def base_candles(self) -> List[dict]:
        """Return just the base candles (no sim overlay), sorted by time."""
        with self.lock:
            return sorted((dict(c) for c in self._historical_candles.values()),
                          key=lambda c: c["time"])

    def get_candles(self) -> List[dict]:
        """
        Return the merged candle series:
        - generated base candles
        - sim trade candles overlaid/appended on top
        A sim trade in the same time bucket as a base candle updates that
        candle's high/low/close/volume (market impact is visible).
        """
        with self.lock:
            merged: Dict[int, dict] = {t: dict(c) for t, c in self._historical_candles.items()}

            last_hist_time = max(merged.keys()) if merged else 0

            for bucket_ms, sc in self._candles.items():
                t = sc["time"]  # seconds
                if t in merged:
                    hc = merged[t]
                    merged[t] = {
                        "time":   t,
                        "open":   hc["open"],              # keep base open
                        "high":   max(hc["high"], sc["high"]),
                        "low":    min(hc["low"],  sc["low"]),
                        "close":  sc["close"],             # sim close wins
                        "volume": hc.get("volume", 0.0) + sc["volume"],
                    }
                elif t > last_hist_time:
                    merged[t] = dict(sc)

            # Bridge the gap between the last base candle and the first sim
            # trade candle. The base ends at startup; a trade minutes later
            # lands in a much newer 10s bucket, leaving empty buckets in
            # between that render as a visible chart gap. Fill each empty
            # bucket with a flat candle (last known close on all OHLC, zero
            # volume) so the series is continuous. Anchored to last_hist_time
            # (the last *base* candle) — not max(merged), which now includes
            # the sim candles we're bridging to.
            if self._candles and last_hist_time:
                interval_sec = self.CANDLE_INTERVAL_MS // 1000
                first_sim_time = min(sc["time"] for sc in self._candles.values())
                if first_sim_time > last_hist_time + interval_sec:
                    last_close = merged[last_hist_time]["close"]
                    t = last_hist_time + interval_sec
                    while t < first_sim_time:
                        if t not in merged:
                            merged[t] = {
                                "time":   t,
                                "open":   last_close,
                                "high":   last_close,
                                "low":    last_close,
                                "close":  last_close,
                                "volume": 0.0,
                            }
                        t += interval_sec

        return sorted(merged.values(), key=lambda c: c["time"])

    # ------------------------------------------------------------------ price ingestion
    def _ingest_price(self, price: float) -> None:
        """Thread-safe: push one price tick into the engine and the price history."""
        with self.lock:
            self.manager.on_price_update(price)
        self.price_history.append((time.time(), price))

    # ------------------------------------------------------------------ mock feed
    def _run_mock(self) -> None:
        """
        Random-walk price feed around the current reference price.

        We re-read the latest price each tick so the walk follows any market
        impact from executed sim trades. The step is proportional to the price
        so it behaves sensibly across symbols (BTC ~$60k … SOL ~$60).
        """
        self.status = "streaming"
        while not self._stop_flag.is_set():
            base = self.last_price if self.last_price is not None else self._mock_price
            price = max(1.0, base + random.uniform(-0.0005, 0.0005) * base)
            self._ingest_price(price)
            # Keep the chart anchor in step with the live feed so the base used
            # by generate_mock_candles() (on reset) never drifts away from the
            # price the user sees. Previously only trades updated _mock_price.
            self._mock_price = price
            time.sleep(0.5)
        self.status = "idle"

    # ------------------------------------------------------------------ public control
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_flag.clear()
        self._thread = threading.Thread(target=self._run_mock, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_flag.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._thread = None
        self.status = "idle"

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def last_price(self) -> Optional[float]:
        return self.price_history[-1][1] if self.price_history else None
