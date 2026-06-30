import sqlite3
from pathlib import Path

DB_PATH = Path(_file_).with_name("database.db")
SCHEMA_PATH = Path(_file_).with_name("schema.sql")


def get_connection():
    return sqlite3.connect(DB_PATH, check_same_thread=False)


def init_db():
    with get_connection() as conn:
        schema = SCHEMA_PATH.read_text()
        conn.executescript(schema)
        conn.commit()


def save_trade(trade):
    with get_connection() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO executed_trades (
                trade_id,
                symbol,
                price,
                quantity,
                buy_order_id,
                sell_order_id,
                timestamp,
                aggressor_side
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade.trade_id,
                trade.symbol,
                trade.price,
                trade.quantity,
                trade.buy_order_id,
                trade.sell_order_id,
                trade.timestamp,
                trade.aggressor_side.value,
            ),
        )
        conn.commit()


def get_trades(symbol, limit=200):
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
                trade_id,
                symbol,
                price,
                quantity,
                buy_order_id,
                sell_order_id,
                timestamp,
                aggressor_side
            FROM executed_trades
            WHERE symbol = ?
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (symbol.upper(), limit),
        ).fetchall()

    return [dict(row) for row in rows]