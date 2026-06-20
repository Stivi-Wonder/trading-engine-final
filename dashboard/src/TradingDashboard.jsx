import React, {
  useState, useEffect, useRef, useMemo, useCallback,
} from "react";
import { createChart, CrosshairMode } from "lightweight-charts";
import {
  Activity, ArrowUpRight, ArrowDownRight, Circle, Wifi, WifiOff,
  TrendingUp, X, ChevronDown, Layers, Clock, Zap, RefreshCw, Droplets,
} from "lucide-react";

/* ============================================================================
   Design tokens
   ========================================================================== */
const C = {
  buy:    "#34d399",
  sell:   "#fb7185",
  accent: "#22d3ee",
  bg:     "#0a0e14",
  panel:  "#111722",
  panel2: "#0d131c",
  border: "#1e2733",
  text:   "#e6edf3",
  dim:    "#7d8893",
  faint:  "#4a5560",
  input:       "#1b2433",
  inputBorder: "#384a61",
};

/* ============================================================================
   Symbol catalogue
   ========================================================================== */
const SYMBOLS = [
  { sym: "BTCUSDT", name: "Bitcoin",  base: "BTC",  refPrice: 60000 },
  { sym: "ETHUSDT", name: "Ethereum", base: "ETH",  refPrice: 3000  },
  { sym: "BNBUSDT", name: "BNB",      base: "BNB",  refPrice: 600   },
  { sym: "SOLUSDT", name: "Solana",   base: "SOL",  refPrice: 150   },
];

/* ============================================================================
   Backend wiring
   ========================================================================== */
const API_BASE = "http://localhost:8000";
const WS_BASE  = API_BASE.replace("http", "ws");

/* Reconnecting WebSocket helper: retries with a short backoff when the
   connection drops, and reports open/closed state so the UI's "Connected"
   indicator tells the truth (previously it stayed green after a backend
   restart while every panel silently froze). */
function subscribeWS(path, onMsg, onState) {
  let ws = null, closed = false, timer = null;
  const connect = () => {
    if (closed) return;
    ws = new WebSocket(`${WS_BASE}${path}`);
    ws.onopen    = () => { if (onState) onState(true); };
    ws.onmessage = (e) => { try { onMsg(JSON.parse(e.data)); } catch {} };
    ws.onerror   = () => { try { ws.close(); } catch {} };
    ws.onclose   = () => {
      if (closed) return;
      if (onState) onState(false);
      timer = setTimeout(connect, 1500);
    };
  };
  connect();
  return () => {
    closed = true;
    if (timer) clearTimeout(timer);
    try { ws && ws.close(); } catch {}
  };
}

const api = {
  async submitOrder(order) {
    const r = await fetch(`${API_BASE}/api/orders`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify(order),
    });
    const data = await r.json();
    if (!r.ok) throw Object.assign(new Error(data.detail || "Order failed"), { status: r.status, data });
    return data;
  },
  async cancelOrder(id) {
    const r = await fetch(`${API_BASE}/api/orders/${id}`, { method: "DELETE" });
    const data = await r.json();
    if (!r.ok) throw Object.assign(new Error(data.detail || "Cancel failed"), { status: r.status, data });
    return data;
  },
  async getOpenOrders(sym) {
    const r = await fetch(`${API_BASE}/api/orders/${sym}`);
    return r.ok ? r.json() : [];
  },
  async getTrades(sym) {
    const r = await fetch(`${API_BASE}/api/trades/${sym}`);
    return r.ok ? r.json() : [];
  },
  async getStatus() {
    const r = await fetch(`${API_BASE}/api/status`);
    return r.ok ? r.json() : null;
  },
  // One-shot depth snapshot (used to refresh the book right after placing an
  // order, instead of waiting for the next WebSocket tick).
  async getOrderBook(sym) {
    const r = await fetch(`${API_BASE}/api/orderbook/${sym}`);
    return r.ok ? r.json() : null;
  },
  // Fetch the simulator's current reference price for a symbol
  async fetchPrice(sym) {
    const r = await fetch(`${API_BASE}/api/price/${sym}`);
    return r.ok ? r.json() : null;
  },
  // Fetch the candle series from the backend (base + sim trade overlay)
  async fetchCandles(sym) {
    const r = await fetch(`${API_BASE}/api/candles/${sym}`);
    return r.ok ? r.json() : [];
  },
  // Seed the order book with resting liquidity (the "market maker" knob).
  // qty = per-level size; null lets the backend use the per-symbol default.
  async seedLiquidity(sym, levels = 5, qty = null) {
    const r = await fetch(`${API_BASE}/api/seed/${sym}`, {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ levels, qty }),
    });
    return r.ok ? r.json() : null;
  },
  // Reset the order book for a symbol
  async resetBook(sym) {
    const r = await fetch(`${API_BASE}/api/book/${sym}`, { method: "DELETE" });
    return r.ok ? r.json() : null;
  },
  subscribePrice(sym, onTick, onState) {
    return subscribeWS(`/ws/prices/${sym}`, (d) => onTick(d.price), onState);
  },
  subscribeOrderBook(sym, onSnapshot) {
    return subscribeWS(`/ws/orderbook/${sym}`, onSnapshot);
  },
  subscribeTrades(sym, onBatch) {
    return subscribeWS(`/ws/trades/${sym}`, onBatch);
  },
  subscribeCandles(sym, onUpdate) {
    return subscribeWS(`/ws/candles/${sym}`, onUpdate);
  },
};

/* ============================================================================
   Helpers
   ========================================================================== */
const fmt = (n, d = 2) =>
  n == null || isNaN(n)
    ? "—"
    : Number(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const fmtTime = (ts) =>
  new Date(ts).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

/* ============================================================================
   Toast notifications
   ========================================================================== */
function useToasts() {
  const [toasts, setToasts] = useState([]);
  const toast = useCallback((msg, type = "info") => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev, { id, msg, type }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), 4500);
  }, []);
  return { toasts, toast };
}

function ToastContainer({ toasts }) {
  if (!toasts.length) return null;
  return (
    <div className="fixed top-4 right-4 z-50 flex flex-col gap-2 pointer-events-none">
      {toasts.map((t) => {
        const bg = t.type === "success" ? C.buy
          : t.type === "error"   ? C.sell
          : t.type === "warn"    ? "#f59e0b"
          : C.panel;
        const fg = t.type === "info" ? C.text : "#04141a";
        return (
          <div
            key={t.id}
            className="px-4 py-2.5 rounded-lg text-[12px] font-semibold shadow-xl"
            style={{ background: bg, color: fg, border: `1px solid ${C.border}`, minWidth: 220 }}
          >
            {t.msg}
          </div>
        );
      })}
    </div>
  );
}

/* ============================================================================
   Small UI primitives
   ========================================================================== */
function Panel({ children, className = "", title, icon: Icon, right, style }) {
  return (
    <div
      className={`rounded-xl border flex flex-col min-h-0 ${className}`}
      style={{ background: C.panel, borderColor: C.border, ...style }}
    >
      {title && (
        <div
          className="flex items-center justify-between px-4 py-2.5 border-b shrink-0"
          style={{ borderColor: C.border }}
        >
          <div className="flex items-center gap-2">
            {Icon && <Icon size={14} style={{ color: C.accent }} />}
            <span
              className="text-[11px] font-semibold tracking-[0.14em] uppercase"
              style={{ color: C.dim }}
            >
              {title}
            </span>
          </div>
          {right}
        </div>
      )}
      {children}
    </div>
  );
}

function Pill({ children, tone = "dim" }) {
  const map = {
    buy:    { bg: "rgba(52,211,153,0.12)",  fg: C.buy },
    sell:   { bg: "rgba(251,113,133,0.12)", fg: C.sell },
    dim:    { bg: "rgba(125,136,147,0.12)", fg: C.dim },
    accent: { bg: "rgba(34,211,238,0.12)",  fg: C.accent },
  };
  const t = map[tone] || map.dim;
  return (
    <span
      className="px-1.5 py-0.5 rounded text-[10px] font-bold tracking-wide tabular-nums"
      style={{ background: t.bg, color: t.fg }}
    >
      {children}
    </span>
  );
}

/* ============================================================================
   Navbar
   ========================================================================== */
function Navbar({ connected, symbol, onSymbol, lastPrice, change }) {
  const up = change >= 0;
  return (
    <header
      className="flex items-center gap-4 px-4 h-14 border-b shrink-0 overflow-x-auto"
      style={{ background: C.panel2, borderColor: C.border }}
    >
      <div className="flex items-center gap-2.5 shrink-0">
        <div
          className="grid place-items-center w-8 h-8 rounded-lg"
          style={{ background: "linear-gradient(135deg,#22d3ee,#0891b2)" }}
        >
          <Activity size={18} color="#04141a" strokeWidth={2.5} />
        </div>
        <div className="leading-tight">
          <div className="text-[13px] font-bold tracking-tight whitespace-nowrap" style={{ color: C.text }}>
            Order Book Simulator
          </div>
          <div className="hidden sm:block text-[9px] tracking-[0.2em] uppercase whitespace-nowrap" style={{ color: C.faint }}>
            Price-Time Priority Engine
          </div>
        </div>
      </div>

      {/* Symbol selector */}
      <div className="hidden md:flex items-center gap-1 ml-2">
        {SYMBOLS.map((s) => (
          <button
            key={s.sym}
            onClick={() => onSymbol(s.sym)}
            className="px-2.5 py-1 rounded-md text-[11px] font-semibold tabular-nums transition-colors"
            style={{
              background: symbol === s.sym ? "rgba(34,211,238,0.12)" : "transparent",
              color:      symbol === s.sym ? C.accent : C.dim,
            }}
          >
            {s.sym}
          </button>
        ))}
      </div>

      <div className="hidden lg:flex items-baseline gap-2 ml-1">
        <span className="text-[15px] font-bold tabular-nums" style={{ color: C.text }}>
          ${fmt(lastPrice)}
        </span>
        <span
          className="text-[11px] font-semibold tabular-nums flex items-center gap-0.5"
          style={{ color: up ? C.buy : C.sell }}
        >
          {up ? <ArrowUpRight size={12} /> : <ArrowDownRight size={12} />}
          {up ? "+" : ""}{fmt(change)}%
        </span>
      </div>

      <div className="flex-1" />

      <div
        className="flex items-center gap-2 px-3 h-8 rounded-lg border text-[11px] font-semibold shrink-0"
        style={{ borderColor: C.border, background: C.panel, color: C.dim }}
      >
        <Zap size={13} style={{ color: C.accent }} />
        Microstructure Simulator
      </div>

      <div
        className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border shrink-0"
        style={{ borderColor: C.border, background: C.panel }}
      >
        {connected
          ? <Wifi size={13} style={{ color: C.buy }} />
          : <WifiOff size={13} style={{ color: C.sell }} />}
        <span className="text-[11px] font-semibold" style={{ color: connected ? C.buy : C.sell }}>
          {connected ? "Connected" : "Offline"}
        </span>
        <Circle
          size={7}
          fill={connected ? C.buy : C.sell}
          color={connected ? C.buy : C.sell}
          className={connected ? "animate-pulse" : ""}
        />
      </div>
    </header>
  );
}

/* ============================================================================
   DepthChart — cumulative bid/ask staircase (SVG)
   bids: [[price, qty], ...] sorted high→low (best bid first)
   asks: [[price, qty], ...] sorted low→high (best ask first)
   ========================================================================== */
function DepthChart({ book }) {
  const bids = book?.bids || [];
  const asks = book?.asks || [];

  if (!bids.length && !asks.length) {
    return (
      <div className="flex items-center justify-center h-full" style={{ color: C.faint }}>
        <span className="text-[11px]">No liquidity — seed the book first</span>
      </div>
    );
  }

  // Build cumulative arrays (bids: high→low, so cumulative steps away from best)
  let cum = 0;
  const bidPts = bids.map(([price, qty]) => ({ price, cum: (cum += qty) }));
  cum = 0;
  const askPts = asks.map(([price, qty]) => ({ price, cum: (cum += qty) }));

  const bestBid = bids[0]?.[0];
  const bestAsk = asks[0]?.[0];
  if (!bestBid && !bestAsk) return null;

  const maxCum = Math.max(
    bidPts[bidPts.length - 1]?.cum || 0,
    askPts[askPts.length - 1]?.cum || 0,
    0.001,
  );

  // Price axis spans from worst bid to worst ask; pad 2% either side
  const minP = (bidPts[bidPts.length - 1]?.price ?? bestBid * 0.98) * 0.998;
  const maxP = (askPts[askPts.length - 1]?.price ?? bestAsk * 1.02) * 1.002;

  const W = 560, H = 150, pl = 44, pr = 8, pt = 6, pb = 24;
  const px = (p) => pl + ((p - minP) / (maxP - minP)) * (W - pl - pr);
  const py = (c) => pt + (H - pt - pb) * (1 - c / maxCum);

  // Bid staircase: starts at (bestBid, 0), steps left/down for each level
  let bidPath = `M ${px(bestBid)} ${py(0)}`;
  let prev = 0;
  for (const { price, cum: c } of bidPts) {
    bidPath += ` L ${px(price)} ${py(prev)} L ${px(price)} ${py(c)}`;
    prev = c;
  }
  bidPath += ` L ${px(minP)} ${py(prev)} L ${px(minP)} ${py(0)} Z`;

  // Ask staircase: starts at (bestAsk, 0), steps right/down for each level
  let askPath = `M ${px(bestAsk)} ${py(0)}`;
  prev = 0;
  for (const { price, cum: c } of askPts) {
    askPath += ` L ${px(price)} ${py(prev)} L ${px(price)} ${py(c)}`;
    prev = c;
  }
  askPath += ` L ${px(maxP)} ${py(prev)} L ${px(maxP)} ${py(0)} Z`;

  const priceDecimals = (bestBid || bestAsk || 1) > 1000 ? 0 : (bestBid || 1) > 10 ? 1 : 2;
  const mid = bestBid && bestAsk ? (bestBid + bestAsk) / 2 : null;

  // X-axis: show best bid, best ask, and a couple of outer levels
  const xTicks = [
    ...(bidPts.length >= 3 ? [bidPts[bidPts.length - 1].price] : []),
    ...(bestBid != null ? [bestBid] : []),
    ...(bestAsk != null ? [bestAsk] : []),
    ...(askPts.length >= 3 ? [askPts[askPts.length - 1].price] : []),
  ];

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", height: "100%", display: "block" }}>
      {/* Filled areas */}
      <path d={bidPath} fill="rgba(52,211,153,0.13)" stroke={C.buy} strokeWidth="1.5" strokeLinejoin="round" />
      <path d={askPath} fill="rgba(251,113,133,0.13)" stroke={C.sell} strokeWidth="1.5" strokeLinejoin="round" />

      {/* Mid-price dashed line */}
      {mid && (
        <>
          <line x1={px(mid)} y1={pt} x2={px(mid)} y2={H - pb} stroke={C.faint} strokeWidth="1" strokeDasharray="3,3" />
          <text x={px(mid)} y={pt + 10} textAnchor="middle" fontSize="9" fill={C.faint}>mid</text>
        </>
      )}

      {/* X-axis tick labels */}
      {xTicks.map((p, i) => (
        <text key={i} x={px(p)} y={H - 6} textAnchor="middle" fontSize="9" fill={C.faint}>
          {Number(p).toFixed(priceDecimals)}
        </text>
      ))}

      {/* Y-axis labels (cumulative qty) */}
      {[0.25, 0.5, 0.75, 1].map((f) => {
        const val = maxCum * f;
        return (
          <text key={f} x={pl - 4} y={py(val) + 3} textAnchor="end" fontSize="8" fill={C.faint}>
            {val < 1 ? val.toFixed(2) : val.toFixed(1)}
          </text>
        );
      })}
    </svg>
  );
}

/* ============================================================================
   MetricsBar — spread / depth / imbalance summary strip
   ========================================================================== */
function MetricsBar({ book }) {
  const bids = book?.bids || [];
  const asks = book?.asks || [];
  const bestBid = bids[0]?.[0];
  const bestAsk = asks[0]?.[0];
  const mid       = bestBid != null && bestAsk != null ? (bestBid + bestAsk) / 2 : null;
  const spread    = bestBid != null && bestAsk != null ? bestAsk - bestBid : null;
  const spreadPct = mid && spread ? (spread / mid) * 100 : null;

  const band = mid ? mid * 0.01 : 0;
  const bidD = mid ? bids.filter(([p]) => p >= mid - band).reduce((s, [, q]) => s + q, 0) : 0;
  const askD = mid ? asks.filter(([p]) => p <= mid + band).reduce((s, [, q]) => s + q, 0) : 0;
  const total     = bidD + askD;
  const imbalance = total > 0 ? bidD / total : 0.5;
  const imbalPct  = Math.round(imbalance * 100);

  const stat = (label, value, color = C.text) => (
    <div className="flex flex-col items-center gap-0.5 px-3 shrink-0">
      <span className="text-[9px] uppercase tracking-wider whitespace-nowrap" style={{ color: C.faint }}>{label}</span>
      <span className="text-[12px] font-bold tabular-nums" style={{ color }}>{value}</span>
    </div>
  );
  const divider = <div style={{ width: 1, height: 24, background: C.border, flexShrink: 0 }} />;

  return (
    <div
      className="flex items-center border-b px-2 py-1.5 shrink-0 overflow-x-auto"
      style={{ borderColor: C.border, gap: 0 }}
    >
      {stat("Best Bid", fmt(bestBid), C.buy)}
      {divider}
      {stat("Best Ask", fmt(bestAsk), C.sell)}
      {divider}
      {stat("Spread", spread != null ? fmt(spread, 2) : "—")}
      {stat("Spread %", spreadPct != null ? `${spreadPct.toFixed(3)}%` : "—")}
      {divider}
      {stat("Bid Depth 1%", fmt(bidD, 3), C.buy)}
      {stat("Ask Depth 1%", fmt(askD, 3), C.sell)}
      {divider}
      {/* Imbalance bar */}
      <div className="flex flex-col gap-1 px-3 shrink-0">
        <span className="text-[9px] uppercase tracking-wider whitespace-nowrap" style={{ color: C.faint }}>
          Imbalance — {imbalPct}% bid
        </span>
        <div className="flex h-2 rounded overflow-hidden" style={{ width: 80, background: C.border }}>
          <div style={{ width: `${imbalPct}%`, background: C.buy, transition: "width 0.3s" }} />
          <div style={{ flex: 1, background: C.sell }} />
        </div>
      </div>
    </div>
  );
}

/* ============================================================================
   CandleChart — TradingView lightweight-charts candlestick
   ========================================================================== */
function CandleChart({ candles }) {
  const containerRef = useRef(null);
  const chartRef     = useRef(null);
  const seriesRef    = useRef(null);

  // Create chart once on mount
  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, {
      layout:     { background: { color: "transparent" }, textColor: C.dim },
      grid:       { vertLines: { color: C.border }, horzLines: { color: C.border } },
      crosshair:  { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: C.border },
      timeScale: {
        borderColor: C.border,
        timeVisible: true,
        secondsVisible: true,
        // Axis tick labels in the browser's local timezone (not UTC)
        tickMarkFormatter: (t) => fmtTime(t * 1000),
      },
      // Crosshair tooltip time in local timezone too — reuses fmtTime so it
      // matches the Trade History timestamps exactly.
      localization: {
        timeFormatter: (t) => fmtTime(t * 1000),
      },
      width:  containerRef.current.clientWidth,
      height: containerRef.current.clientHeight,
    });

    const series = chart.addCandlestickSeries({
      upColor:         C.buy,
      downColor:       C.sell,
      borderUpColor:   C.buy,
      borderDownColor: C.sell,
      wickUpColor:     C.buy,
      wickDownColor:   C.sell,
    });

    chartRef.current  = chart;
    seriesRef.current = series;

    const ro = new ResizeObserver(() => {
      if (containerRef.current && chartRef.current) {
        chartRef.current.resize(
          containerRef.current.clientWidth,
          containerRef.current.clientHeight,
        );
      }
    });
    ro.observe(containerRef.current);

    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current  = null;
      seriesRef.current = null;
    };
  }, []);

  // Push new candle data whenever it changes
  useEffect(() => {
    if (!seriesRef.current || !candles.length) return;
    const data = candles
      .filter((c) => c.time != null && c.open != null)
      .map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }))
      .sort((a, b) => a.time - b.time);
    if (data.length) {
      try { seriesRef.current.setData(data); } catch {}
    }
  }, [candles]);

  return <div ref={containerRef} style={{ width: "100%", height: "100%", minHeight: 0 }} />;
}

/* ============================================================================
   OrderBookPanel — bid/ask price ladder with volume bars
   ========================================================================== */
function OrderBookPanel({ book }) {
  // Keep both sides in API order. Bids arrive high→low (best first); asks arrive
  // low→high (best first). The asks section uses flex-col-reverse so the best ask
  // (first element) renders at the bottom, nearest the mid line.
  const bids = (book?.bids || []).slice(0, 50);
  const asks = (book?.asks || []).slice(0, 50);

  const bestBid = book?.bids?.[0]?.[0];
  const bestAsk = book?.asks?.[0]?.[0];
  const mid     = bestBid != null && bestAsk != null ? (bestBid + bestAsk) / 2 : null;

  const maxBidQty = Math.max(...bids.map(([, q]) => q), 0.001);
  const maxAskQty = Math.max(...asks.map(([, q]) => q), 0.001);
  const priceDecimals = (bestBid || 1) > 1000 ? 1 : 2;

  const row = (price, qty, side, maxQty) => (
    <div
      key={`${side}-${price}`}
      className="relative flex items-center justify-between px-3 shrink-0"
      style={{ height: 22 }}
    >
      {/* Depth bar */}
      <div
        className="absolute inset-y-0 right-0"
        style={{
          width:      `${(qty / maxQty) * 100}%`,
          background: side === "bid" ? "rgba(52,211,153,0.09)" : "rgba(251,113,133,0.09)",
        }}
      />
      <span className="relative text-[11px] font-semibold tabular-nums" style={{ color: side === "bid" ? C.buy : C.sell }}>
        {Number(price).toFixed(priceDecimals)}
      </span>
      <span className="relative text-[11px] tabular-nums" style={{ color: C.dim }}>
        {Number(qty).toFixed(3)}
      </span>
    </div>
  );

  return (
    <div className="flex flex-col flex-1 min-h-0 overflow-y-auto">
      {/* Header */}
      <div
        className="flex justify-between px-3 py-1 text-[9px] uppercase tracking-wider shrink-0"
        style={{ color: C.faint }}
      >
        <span>Price</span>
        <span>Qty</span>
      </div>

      {/* Asks — API order is low→high (best ask first). flex-col-reverse renders
          the best ask at the BOTTOM (nearest the mid); the worst ask sits at the
          top and scrolls off. Fixed 45% basis + min-h-0 so it scrolls independently. */}
      <div
        className="flex flex-col-reverse overflow-y-auto min-h-0"
        style={{ flex: "1 1 45%" }}
      >
        {asks.map(([p, q]) => row(p, q, "ask", maxAskQty))}
      </div>

      {/* Mid price divider */}
      <div
        className="flex items-center justify-center shrink-0 border-y"
        style={{ height: 28, borderColor: C.border }}
      >
        <span className="text-[13px] font-bold tabular-nums" style={{ color: C.text }}>
          {mid != null ? Number(mid).toFixed(priceDecimals) : "—"}
        </span>
        <span className="ml-2 text-[10px]" style={{ color: C.faint }}>mid</span>
      </div>

      {/* Bids — API order is high→low (best bid first), rendered top→bottom so the
          best bid sits at the TOP (nearest the mid); the worst bid scrolls off the
          bottom. Fixed 45% basis + min-h-0 so it scrolls independently. */}
      <div
        className="flex flex-col overflow-y-auto min-h-0"
        style={{ flex: "1 1 45%" }}
      >
        {bids.map(([p, q]) => row(p, q, "bid", maxBidQty))}
      </div>
    </div>
  );
}

/* ============================================================================
   OrderForm — place orders (MARKET / LIMIT / STOP_LIMIT / OCO / OTO)
   ========================================================================== */
const ORDER_TYPES = [
  { value: "MARKET",     label: "Market" },
  { value: "LIMIT",      label: "Limit" },
  { value: "STOP_LIMIT", label: "Stop-Limit" },
  { value: "OCO",        label: "OCO (One-Cancels-Other)" },
  { value: "OTO",        label: "OTO (One-Triggers-Other)" },
];

const TIME_IN_FORCE = ["GTC", "IOC", "FOK"];

// Shared input styling. Defined at module scope (not inside OrderForm) so the
// Field component below keeps a stable identity across renders.
const inputStyle = {
  background: C.input,
  border:     `1px solid ${C.inputBorder}`,
  color:      C.text,
};

/* A single labelled numeric input. Hoisted to module scope on purpose: when
   this was defined inside OrderForm it became a brand-new function on every
   render, so React saw a different component type and remounted the <input> —
   which is what stole focus mid-typing. As a stable top-level component the
   input is reconciled in place and keeps focus. */
function Field({ label, value, set, placeholder = "" }) {
  return (
    <div className="flex flex-col gap-1">
      <label className="text-[10px] uppercase tracking-wider" style={{ color: C.faint }}>{label}</label>
      <input
        type="number"
        value={value}
        onChange={(e) => set(e.target.value)}
        placeholder={placeholder}
        className="h-7 px-2.5 rounded text-[12px] font-mono tabular-nums outline-none w-full"
        style={inputStyle}
      />
    </div>
  );
}

const OrderForm = React.memo(function OrderForm({ symbol, lastPrice, onSubmit, toast }) {
  const [side,  setSide]  = useState("BUY");
  const [type,  setType]  = useState("LIMIT");
  const [qty,   setQty]   = useState("");
  const [price, setPrice] = useState("");
  const [stop,  setStop]  = useState("");
  const [slp,   setSlp]   = useState("");   // stop-limit price (OCO second leg)
  const [tif,   setTif]   = useState("GTC");
  const [busy,  setBusy]  = useState(false);

  const needsPrice = type !== "MARKET";
  const needsStop  = ["STOP_LIMIT", "OCO", "OTO"].includes(type);
  const needsSlp   = type === "OCO";
  const needsTif   = ["LIMIT", "STOP_LIMIT"].includes(type);

  const submit = async () => {
    if (!qty || isNaN(+qty) || +qty <= 0)            { toast("Enter a valid quantity", "warn"); return; }
    if (needsPrice && (!price || isNaN(+price)))     { toast("Enter a valid price",    "warn"); return; }
    if (needsStop  && (!stop  || isNaN(+stop)))      { toast("Enter a valid stop price","warn"); return; }
    const payload = {
      symbol,
      side,
      type,
      quantity:       +qty,
      price:          needsPrice ? +price : undefined,
      stopPrice:      needsStop  ? +stop  : undefined,
      stopLimitPrice: needsSlp && slp ? +slp : undefined,
      timeInForce:    tif,
    };
    setBusy(true);
    try {
      await onSubmit(payload);
      setQty("");   // keep price for rapid entry
    } catch { /* errors surfaced by onSubmit */ }
    finally { setBusy(false); }
  };

  // Seed the price field once from the initial reference price. `lastPrice` is
  // passed as a stable seed (it does not tick live), and a ref guards the
  // one-time write so this effect never depends on lastPrice and never causes a
  // re-render after the initial seed — keeping inputs from losing focus.
  const priceSeeded = useRef(false);
  useEffect(() => {
    if (!priceSeeded.current && lastPrice != null) {
      setPrice(String(Math.round(lastPrice)));
      priceSeeded.current = true;
    }
  });

  return (
    <div className="flex flex-col flex-1 min-h-0">
      {/* Scrollable form body — fields scroll here; the submit button below
          stays pinned so it can never scroll out of view. */}
      <div className="flex flex-col gap-2 p-3 overflow-y-auto flex-1 min-h-0">
      {/* Buy / Sell toggle */}
      <div className="flex gap-1.5">
        {["BUY", "SELL"].map((s) => (
          <button
            key={s}
            onClick={() => setSide(s)}
            className="flex-1 h-8 rounded font-bold text-[12px] transition-all"
            style={{
              background: side === s ? (s === "BUY" ? C.buy : C.sell) : "transparent",
              color:      side === s ? "#04141a" : (s === "BUY" ? C.buy : C.sell),
              border:     `1px solid ${s === "BUY" ? C.buy : C.sell}`,
            }}
          >
            {s}
          </button>
        ))}
      </div>

      {/* Order type selector */}
      <div className="flex flex-col gap-1">
        <label className="text-[10px] uppercase tracking-wider" style={{ color: C.faint }}>Order Type</label>
        <div className="relative">
          <select
            value={type}
            onChange={(e) => setType(e.target.value)}
            className="w-full h-7 pl-2.5 pr-7 rounded text-[12px] appearance-none outline-none"
            style={inputStyle}
          >
            {ORDER_TYPES.map((t) => (
              <option key={t.value} value={t.value}>{t.label}</option>
            ))}
          </select>
          <ChevronDown size={12} className="absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none" style={{ color: C.faint }} />
        </div>
      </div>

      {/* Quantity */}
      <Field label="Quantity" value={qty} set={setQty} placeholder="e.g. 0.1" />

      {/* Price */}
      {needsPrice && (
        <Field
          label={type === "OTO" ? "Price (primary limit)" : "Price"}
          value={price}
          set={setPrice}
          placeholder={lastPrice ? String(Math.round(lastPrice)) : ""}
        />
      )}

      {/* Stop price */}
      {needsStop && (
        <Field
          label={type === "OTO" ? "Stop Price (secondary trigger)" : "Stop Price"}
          value={stop}
          set={setStop}
          placeholder=""
        />
      )}

      {/* Stop-limit price (OCO only) */}
      {needsSlp && (
        <Field label="Stop-Limit Price (OCO leg, optional)" value={slp} set={setSlp} placeholder="defaults to stop price" />
      )}

      {/* Time-in-force (limit/stop-limit only) */}
      {needsTif && (
        <div className="flex flex-col gap-1">
          <label className="text-[10px] uppercase tracking-wider" style={{ color: C.faint }}>Time in Force</label>
          <div className="flex gap-1">
            {TIME_IN_FORCE.map((t) => (
              <button
                key={t}
                onClick={() => setTif(t)}
                className="flex-1 h-7 rounded text-[10px] font-bold"
                style={{
                  background: tif === t ? "rgba(34,211,238,0.15)" : "transparent",
                  color:      tif === t ? C.accent : C.faint,
                  border:     `1px solid ${tif === t ? C.accent : C.border}`,
                }}
              >
                {t}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Contextual hints */}
      {type === "OCO" && (
        <p className="text-[10px] leading-relaxed rounded p-2" style={{ color: C.faint, background: C.panel2 }}>
          <b>OCO:</b> Limit take-profit @ <b>Price</b> + stop-limit @ <b>Stop Price</b>.
          Filling or cancelling either leg cancels the other.
        </p>
      )}
      {type === "OTO" && (
        <p className="text-[10px] leading-relaxed rounded p-2" style={{ color: C.faint, background: C.panel2 }}>
          <b>OTO:</b> Primary limit @ <b>Price</b>. When filled, activates a stop order
          @ <b>Stop Price</b> on the opposite side (exit hedge).
        </p>
      )}

      </div>

      {/* Submit — pinned footer, always visible regardless of form scroll */}
      <div
        className="p-3 pt-2 border-t shrink-0"
        style={{ borderColor: C.border, background: C.panel }}
      >
        <button
          onClick={submit}
          disabled={busy}
          className="w-full h-9 rounded font-bold text-[13px] transition-all"
          style={{
            background: side === "BUY" ? C.buy : C.sell,
            color:      "#04141a",
            opacity:    busy ? 0.6 : 1,
            cursor:     busy ? "not-allowed" : "pointer",
          }}
        >
          {busy ? "Placing…" : `${side} ${type}`}
        </button>
      </div>
    </div>
  );
});

/* ============================================================================
   SeedPanel — seed / reset controls (sits at the bottom of the order form card)
   ========================================================================== */
function SeedPanel({ symbol, onSeed, onReset }) {
  const [levels, setLevels] = useState(5);
  const [qty,    setQty]    = useState("");
  const [busy,   setBusy]   = useState(false);

  const go = async (fn) => { setBusy(true); try { await fn(); } finally { setBusy(false); } };

  return (
    <div className="flex flex-col gap-2 p-3 border-t shrink-0" style={{ borderColor: C.border }}>
      <div className="flex gap-2">
        <div className="flex flex-col gap-1 flex-1">
          <label className="text-[10px] uppercase tracking-wider" style={{ color: C.faint }}>Levels</label>
          <input
            type="number" min={1} max={20} value={levels}
            onChange={(e) => setLevels(Number(e.target.value))}
            className="h-7 px-2 rounded text-[11px] font-mono outline-none"
            style={{ background: C.input, border: `1px solid ${C.inputBorder}`, color: C.text }}
          />
        </div>
        <div className="flex flex-col gap-1 flex-1">
          <label className="text-[10px] uppercase tracking-wider" style={{ color: C.faint }}>Qty / Level</label>
          <input
            type="number" value={qty} placeholder="default"
            onChange={(e) => setQty(e.target.value)}
            className="h-7 px-2 rounded text-[11px] font-mono outline-none"
            style={{ background: C.input, border: `1px solid ${C.inputBorder}`, color: C.text }}
          />
        </div>
      </div>
      <div className="flex gap-2">
        <button
          onClick={() => go(() => onSeed(levels, qty ? +qty : null))}
          disabled={busy}
          className="flex-1 h-8 rounded text-[11px] font-bold flex items-center justify-center gap-1.5"
          style={{ background: "rgba(34,211,238,0.12)", color: C.accent, border: `1px solid ${C.accent}` }}
        >
          <Droplets size={12} /> Seed Book
        </button>
        <button
          onClick={() => go(onReset)}
          disabled={busy}
          className="h-8 px-3 rounded text-[11px] font-bold flex items-center justify-center gap-1.5"
          style={{ background: "rgba(251,113,133,0.08)", color: C.sell, border: `1px solid ${C.sell}` }}
        >
          <RefreshCw size={12} /> Reset
        </button>
      </div>
    </div>
  );
}

/* ============================================================================
   OpenOrdersPanel
   ========================================================================== */
function OpenOrdersPanel({ orders, onCancel }) {
  if (!orders.length) {
    return (
      <div className="flex items-center justify-center flex-1 text-[11px]" style={{ color: C.faint }}>
        No open orders
      </div>
    );
  }
  const AMBER = "#f59e0b";
  return (
    <div className="overflow-y-auto flex-1">
      {orders.map((o) => (
        <div
          key={o.id}
          className="flex items-center gap-2 px-3 py-1.5 border-b text-[11px]"
          style={{ borderColor: C.border }}
        >
          <Pill tone={o.side === "BUY" ? "buy" : "sell"}>{o.side}</Pill>
          <span className="flex-1 font-mono tabular-nums truncate" style={{ color: C.text }}>
            {o.type} {fmt(o.qty, 4)} @ {o.price ? fmt(o.price) : "MKT"}
            {o.group_label && (
              <span
                className="ml-1.5 px-1 rounded text-[9px] font-bold align-middle"
                style={{ color: AMBER, border: `1px solid ${AMBER}66` }}
                title={`Leg of a ${o.group_label} order`}
              >
                {o.group_label}
              </span>
            )}
          </span>
          {o.pending ? (
            <span className="text-[10px] font-semibold whitespace-nowrap" style={{ color: AMBER }}>
              PENDING STOP
            </span>
          ) : (
            <span className="text-[10px]" style={{ color: C.faint }}>{o.status}</span>
          )}
          <button
            onClick={() => onCancel(o.id)}
            className="p-0.5 rounded hover:opacity-70"
            style={{ color: C.faint }}
            title="Cancel"
          >
            <X size={11} />
          </button>
        </div>
      ))}
    </div>
  );
}

/* ============================================================================
   TradesPanel — executed sim trades
   ========================================================================== */
function TradesPanel({ trades }) {
  if (!trades.length) {
    return (
      <div className="flex items-center justify-center flex-1 text-[11px]" style={{ color: C.faint }}>
        No executed trades yet
      </div>
    );
  }
  return (
    <div className="flex flex-col overflow-hidden flex-1 min-h-0">
      <div
        className="flex justify-between px-3 py-1 text-[9px] uppercase tracking-wider shrink-0"
        style={{ color: C.faint, background: C.panel }}
      >
        <span>Side</span><span>Price</span><span>Qty</span><span>Time</span>
      </div>
      <div className="overflow-y-auto flex-1">
        {trades.slice(0, 100).map((t) => (
          <div
            key={t.id}
            className="flex items-center gap-2 px-3 border-b text-[11px] tabular-nums"
            style={{ borderColor: C.border, height: 22 }}
          >
            <span className="w-9 font-bold shrink-0" style={{ color: t.side === "BUY" ? C.buy : C.sell }}>
              {t.side}
            </span>
            <span className="flex-1 font-mono" style={{ color: C.text }}>{fmt(t.price)}</span>
            <span style={{ color: C.dim }}>{fmt(t.qty, 4)}</span>
            <span style={{ color: C.faint }}>{fmtTime(t.ts * 1000)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ============================================================================
   TradingDashboard — root component
   ========================================================================== */
export default function TradingDashboard() {
  const [symbol,     setSymbol]     = useState("BTCUSDT");
  const [connected,  setConnected]  = useState(false);
  const [lastPrice,  setLastPrice]  = useState(null);
  const [refPrice,   setRefPrice]   = useState(null);
  const [book,       setBook]       = useState(null);
  const [candles,    setCandles]    = useState([]);
  const [trades,     setTrades]     = useState([]);
  const [openOrders, setOpenOrders] = useState([]);
  const [centerTab,  setCenterTab]  = useState("chart"); // "chart" | "depth"
  const { toasts, toast } = useToasts();

  // Captures the reference price once per symbol so OrderForm gets a *stable*
  // seed value instead of a live-ticking prop. A ref (not state) means the live
  // price WS updates don't re-render the dashboard's children every second.
  const seedPriceRef = useRef(null);

  const change = useMemo(() => {
    if (!lastPrice || !refPrice) return 0;
    return ((lastPrice - refPrice) / refPrice) * 100;
  }, [lastPrice, refPrice]);

  // Re-wire all WebSocket subscriptions when symbol changes
  useEffect(() => {
    // Reset stale state immediately
    setBook(null);
    setTrades([]);
    setOpenOrders([]);
    setCandles([]);
    setConnected(false);
    setLastPrice(null);
    setRefPrice(null);
    seedPriceRef.current = null;   // re-capture the seed for the new symbol

    // Track how many WS streams are open for the "Connected" indicator
    let openStreams = 0;
    const onState = (up) => {
      openStreams = Math.max(0, openStreams + (up ? 1 : -1));
      setConnected(openStreams > 0);
    };

    const unsubs = [
      api.subscribePrice(symbol, (price) => {
        setLastPrice(price);
        setRefPrice((prev) => prev ?? price);
        // Capture the first price as OrderForm's stable seed (once per symbol).
        if (seedPriceRef.current == null) seedPriceRef.current = price;
      }, onState),
      api.subscribeOrderBook(symbol, setBook),
      api.subscribeTrades(symbol, (batch) => {
        setTrades((prev) => [...[...batch].reverse(), ...prev].slice(0, 200));
      }),
      api.subscribeCandles(symbol, setCandles),
    ];

    // Initial REST fetch for things not pushed over WS
    api.getOpenOrders(symbol).then(setOpenOrders).catch(() => {});
    api.fetchCandles(symbol).then(setCandles).catch(() => {});

    return () => unsubs.forEach((u) => u());
  }, [symbol]);

  // Light polling for open orders (catches fills / expirations missed via WS)
  useEffect(() => {
    const id = setInterval(() => {
      api.getOpenOrders(symbol).then(setOpenOrders).catch(() => {});
    }, 3000);
    return () => clearInterval(id);
  }, [symbol]);

  // useCallback keeps this a stable reference so React.memo(OrderForm) doesn't
  // re-render on every parent (WebSocket-driven) render. Deps: symbol + toast
  // (toast is already stable via useToasts); the state setters are stable.
  const handleSubmit = useCallback(async (order) => {
    try {
      const result = await api.submitOrder(order);
      toast(`${order.side} ${order.type} placed`, "success");
      // Refresh immediately so a large resting order (LIMIT / STOP_LIMIT, and
      // the legs of OCO / OTO) appears in both the Open Orders panel and the
      // order book without waiting for the next ~1s WebSocket snapshot.
      api.getOpenOrders(symbol).then(setOpenOrders).catch(() => {});
      api.getOrderBook(symbol).then((b) => { if (b) setBook(b); }).catch(() => {});
      return result;
    } catch (e) {
      // 422 = engine rejected the order (e.g. a market order with no resting
      // liquidity to fill against).
      const msg = e.status === 422 ? "Order rejected — no liquidity"
                                   : (e.message || "Order failed");
      toast(msg, "error");
      throw e;
    }
  }, [symbol, toast]);

  const handleCancel = async (id) => {
    try {
      await api.cancelOrder(id);
      toast("Order cancelled", "warn");
      api.getOpenOrders(symbol).then(setOpenOrders);
    } catch (e) {
      toast(e.message || "Cancel failed", "error");
    }
  };

  const handleSeed = async (levels, qty) => {
    await api.seedLiquidity(symbol, levels, qty);
    toast(`Seeded ${levels} levels`, "success");
  };

  const handleReset = async () => {
    await api.resetBook(symbol);
    setTrades([]);
    setOpenOrders([]);
    toast("Book reset", "warn");
  };

  return (
    <div className="flex flex-col h-screen overflow-hidden" style={{ background: C.bg, color: C.text }}>
      <Navbar
        connected={connected}
        symbol={symbol}
        onSymbol={(s) => { setSymbol(s); setRefPrice(null); }}
        lastPrice={lastPrice}
        change={change}
      />

      {/*
        3-column layout:
          Left  (260px): Order form + Open orders
          Center (flex): Price chart + Depth chart + Trades
          Right  (220px): Order book ladder
      */}
      <div
        className="flex-1 min-h-0 p-2 gap-2"
        style={{ display: "grid", gridTemplateColumns: "260px 1fr 220px", gridTemplateRows: "1fr" }}
      >

        {/* ── LEFT column ── */}
        <div className="flex flex-col gap-2 min-h-0 overflow-hidden">
          {/* Place Order is height-bounded (flex-[2]) so the form body can
              scroll internally; the submit button + seed controls stay pinned. */}
          <Panel title="Place Order" icon={Zap} className="flex-[2] min-h-0">
            <OrderForm
              symbol={symbol}
              lastPrice={seedPriceRef.current}
              onSubmit={handleSubmit}
              toast={toast}
            />
            <SeedPanel symbol={symbol} onSeed={handleSeed} onReset={handleReset} />
          </Panel>

          <Panel title="Open Orders" icon={Clock} className="flex-1 min-h-0">
            <OpenOrdersPanel orders={openOrders} onCancel={handleCancel} />
          </Panel>
        </div>

        {/* ── CENTER column ── */}
        <div className="flex flex-col gap-2 min-h-0 overflow-hidden">
          {/*
            Chart / Depth view — tab switcher in the header toggles between the
            two; only one renders at a time. Fills all remaining vertical space
            (flex-1 + min-h-0) regardless of the trade tape below.
          */}
          <Panel
            title={centerTab === "chart" ? "Price Chart" : "Market Depth"}
            icon={centerTab === "chart" ? TrendingUp : Layers}
            className="flex-1 min-h-0"
            right={
              <div className="flex gap-1">
                {[
                  { key: "chart", label: "Price Chart" },
                  { key: "depth", label: "Market Depth" },
                ].map((t) => {
                  const active = centerTab === t.key;
                  return (
                    <button
                      key={t.key}
                      onClick={() => setCenterTab(t.key)}
                      className="px-2.5 py-1 rounded-md text-[10px] font-semibold tracking-wide transition-colors"
                      style={{
                        background: active ? "rgba(34,211,238,0.12)" : "transparent",
                        color:      active ? C.accent : C.dim,
                        border:     `1px solid ${active ? C.accent : C.border}`,
                      }}
                    >
                      {t.label}
                    </button>
                  );
                })}
              </div>
            }
          >
            {centerTab === "chart" ? (
              /* Candle chart fills the panel body */
              <div className="flex-1 min-h-0">
                <CandleChart candles={candles} symbol={symbol} />
              </div>
            ) : (
              /* Market Depth: metrics strip + SVG staircase fill the panel body */
              <div className="flex flex-col flex-1 min-h-0">
                <MetricsBar book={book} />
                <div style={{ flex: 1, minHeight: 0, paddingTop: 4 }}>
                  <DepthChart book={book} />
                </div>
              </div>
            )}
          </Panel>

          {/* Trade tape — fixed 180px, never grows or pushes the chart out */}
          <Panel title="Trade History" icon={Activity} className="shrink-0" style={{ height: 180 }}>
            <TradesPanel trades={trades} />
          </Panel>
        </div>

        {/* ── RIGHT column ── */}
        <Panel title="Order Book" icon={Layers} className="min-h-0">
          <OrderBookPanel book={book} symbol={symbol} />
        </Panel>
      </div>

      <ToastContainer toasts={toasts} />
    </div>
  );
}
