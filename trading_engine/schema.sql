CREATE TABLE IF NOT EXISTS executed_trades (
    trade_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    quantity REAL NOT NULL,
    buy_order_id TEXT NOT NULL,
    sell_order_id TEXT NOT NULL,
    timestamp INTEGER NOT NULL,
    aggressor_side TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_executed_trades_symbol_ts
ON executed_trades(symbol, timestamp);