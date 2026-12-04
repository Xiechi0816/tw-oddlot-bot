import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import config

DB_PATH = config.BASE_DIR / "data" / "bot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS symbols (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('TWSE', 'TPEX')),
    kind TEXT NOT NULL CHECK (kind IN ('stock', 'etf')),
    excluded_reason TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_bars (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL NOT NULL,
    volume INTEGER,
    value INTEGER,
    oddlot_value INTEGER,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS watchlist (
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    rank INTEGER NOT NULL,
    score REAL NOT NULL,
    ai_risk TEXT,
    ai_note TEXT,
    PRIMARY KEY (date, symbol)
);

CREATE TABLE IF NOT EXISTS holdings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL CHECK (mode IN ('sim', 'live')),
    ladder TEXT NOT NULL CHECK (ladder IN ('A', 'B')),
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('stock', 'etf')),
    shares INTEGER NOT NULL,
    cost REAL NOT NULL,
    entry_date TEXT NOT NULL,
    high_since_entry REAL NOT NULL,
    low_since_entry REAL NOT NULL,
    stop_price REAL NOT NULL,
    ladder_stage INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    exit_price REAL,
    exit_date TEXT,
    exit_reason TEXT,
    net_pnl REAL,
    buy_signal_id INTEGER REFERENCES signals(id)
);

CREATE INDEX IF NOT EXISTS idx_holdings_open ON holdings(status, mode, ladder);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('sim', 'live')),
    symbol TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN (
        'BUY', 'STOP_WARN', 'STOP', 'LOCK_UP', 'SELL_SUGGEST',
        'TIME_EXIT', 'NEWS', 'EX_DIV', 'MARKET_DROP', 'SYSTEM'
    )),
    price REAL,
    suggested_price REAL,
    shares INTEGER,
    stop_price REAL,
    reason TEXT,
    ai_verdict TEXT CHECK (ai_verdict IN ('pass', 'block', NULL)),
    ai_risk TEXT,
    ai_summary TEXT,
    ai_source_level TEXT,
    holding_id INTEGER REFERENCES holdings(id),
    telegram_msg_id INTEGER,
    user_action TEXT CHECK (user_action IN ('bought', 'sold', 'skipped', NULL)),
    action_ts TEXT,
    actual_price REAL,
    actual_shares INTEGER
);

CREATE INDEX IF NOT EXISTS idx_signals_symbol_ts ON signals(symbol, ts);

CREATE TABLE IF NOT EXISTS notify_state (
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    condition TEXT NOT NULL,
    first_sent_ts TEXT NOT NULL,
    last_sent_ts TEXT NOT NULL,
    send_count INTEGER NOT NULL DEFAULT 1,
    resolved INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, symbol, condition)
);

CREATE TABLE IF NOT EXISTS fetch_log (
    date TEXT NOT NULL,
    market TEXT NOT NULL,
    rows INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (date, market)
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    date TEXT NOT NULL,
    mode TEXT NOT NULL,
    ladder TEXT NOT NULL,
    realized_pnl REAL NOT NULL,
    unrealized_pnl REAL NOT NULL,
    open_positions INTEGER NOT NULL,
    PRIMARY KEY (date, mode, ladder)
);
"""


def now_ts():
    return config.now().replace(tzinfo=None).isoformat(timespec="seconds")


def today():
    return config.today().isoformat()


@contextmanager
def connect(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path=DB_PATH):
    with connect(path) as conn:
        conn.executescript(SCHEMA)


def upsert_symbols(conn, rows):
    ts = now_ts()
    conn.executemany(
        """INSERT INTO symbols (symbol, name, market, kind, excluded_reason, updated_at)
           VALUES (:symbol, :name, :market, :kind, :excluded_reason, :ts)
           ON CONFLICT(symbol) DO UPDATE SET
             name = excluded.name, market = excluded.market, kind = excluded.kind,
             excluded_reason = excluded.excluded_reason, updated_at = excluded.updated_at""",
        [{**r, "excluded_reason": r.get("excluded_reason"), "ts": ts} for r in rows],
    )


def upsert_bars(conn, rows):
    conn.executemany(
        """INSERT INTO daily_bars (symbol, date, open, high, low, close, volume, value, oddlot_value)
           VALUES (:symbol, :date, :open, :high, :low, :close, :volume, :value, :oddlot_value)
           ON CONFLICT(symbol, date) DO UPDATE SET
             open = excluded.open, high = excluded.high, low = excluded.low,
             close = excluded.close, volume = excluded.volume, value = excluded.value,
             oddlot_value = COALESCE(excluded.oddlot_value, daily_bars.oddlot_value)""",
        [{"oddlot_value": None, "open": None, "high": None, "low": None,
          "volume": None, "value": None, **r} for r in rows],
    )


def get_bars(conn, symbol, limit=120):
    rows = conn.execute(
        "SELECT * FROM daily_bars WHERE symbol = ? ORDER BY date DESC LIMIT ?",
        (symbol, limit),
    ).fetchall()
    return list(reversed(rows))


def save_watchlist(conn, day, rows):
    conn.execute("DELETE FROM watchlist WHERE date = ?", (day,))
    conn.executemany(
        """INSERT INTO watchlist (date, symbol, kind, rank, score, ai_risk, ai_note)
           VALUES (:date, :symbol, :kind, :rank, :score, :ai_risk, :ai_note)""",
        [{"date": day, "ai_risk": None, "ai_note": None, **r} for r in rows],
    )


def get_watchlist(conn, day):
    return conn.execute(
        "SELECT * FROM watchlist WHERE date = ? ORDER BY rank", (day,)
    ).fetchall()


def record_signal(conn, **fields):
    fields.setdefault("ts", now_ts())
    cols = ", ".join(fields)
    marks = ", ".join(f":{k}" for k in fields)
    cur = conn.execute(f"INSERT INTO signals ({cols}) VALUES ({marks})", fields)
    return cur.lastrowid


def update_signal(conn, signal_id, **fields):
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    conn.execute(f"UPDATE signals SET {sets} WHERE id = :id", {**fields, "id": signal_id})


def set_user_action(conn, signal_id, action, actual_price=None, actual_shares=None):
    update_signal(conn, signal_id, user_action=action, action_ts=now_ts(),
                  actual_price=actual_price, actual_shares=actual_shares)


def open_holding(conn, mode, ladder, symbol, kind, shares, cost, stop_price,
                 buy_signal_id=None, entry_date=None):
    cur = conn.execute(
        """INSERT INTO holdings (mode, ladder, symbol, kind, shares, cost, entry_date,
             high_since_entry, low_since_entry, stop_price, buy_signal_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (mode, ladder, symbol, kind, shares, cost, entry_date or today(),
         cost, cost, stop_price, buy_signal_id),
    )
    return cur.lastrowid


def get_open_holdings(conn, mode=None, ladder=None):
    sql = "SELECT * FROM holdings WHERE status = 'open'"
    args = []
    if mode:
        sql += " AND mode = ?"
        args.append(mode)
    if ladder:
        sql += " AND ladder = ?"
        args.append(ladder)
    return conn.execute(sql + " ORDER BY entry_date", args).fetchall()


def update_extremes(conn, holding_id, price):
    conn.execute(
        """UPDATE holdings SET
             high_since_entry = MAX(high_since_entry, ?),
             low_since_entry = MIN(low_since_entry, ?)
           WHERE id = ? AND status = 'open'""",
        (price, price, holding_id),
    )


def set_stop(conn, holding_id, stop_price, ladder_stage):
    conn.execute(
        "UPDATE holdings SET stop_price = ?, ladder_stage = ? WHERE id = ?",
        (stop_price, ladder_stage, holding_id),
    )


def close_holding(conn, holding_id, exit_price, exit_reason, net_pnl, exit_date=None):
    conn.execute(
        """UPDATE holdings SET status = 'closed', exit_price = ?, exit_date = ?,
             exit_reason = ?, net_pnl = ?
           WHERE id = ? AND status = 'open'""",
        (exit_price, exit_date or today(), exit_reason, net_pnl, holding_id),
    )


def realized_pnl(conn, mode, ladder):
    row = conn.execute(
        """SELECT COALESCE(SUM(net_pnl), 0) AS pnl FROM holdings
           WHERE status = 'closed' AND mode = ? AND ladder = ?""",
        (mode, ladder),
    ).fetchone()
    return row["pnl"]


def should_notify(conn, symbol, condition, cooldown_minutes=None, max_sends=1, day=None):
    day = day or today()
    row = conn.execute(
        "SELECT * FROM notify_state WHERE day = ? AND symbol = ? AND condition = ?",
        (day, symbol, condition),
    ).fetchone()
    if row is None:
        return True
    if row["resolved"] or row["send_count"] >= max_sends:
        return False
    if cooldown_minutes is None:
        return False
    last = datetime.fromisoformat(row["last_sent_ts"])
    current = datetime.fromisoformat(now_ts())
    return (current - last).total_seconds() >= cooldown_minutes * 60


def mark_notified(conn, symbol, condition, day=None):
    day = day or today()
    ts = now_ts()
    conn.execute(
        """INSERT INTO notify_state (day, symbol, condition, first_sent_ts, last_sent_ts)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(day, symbol, condition) DO UPDATE SET
             last_sent_ts = excluded.last_sent_ts, send_count = send_count + 1""",
        (day, symbol, condition, ts, ts),
    )


def get_notify(conn, symbol, condition, day=None):
    return conn.execute(
        "SELECT * FROM notify_state WHERE day = ? AND symbol = ? AND condition = ?",
        (day or today(), symbol, condition),
    ).fetchone()


def last_signal_for(conn, holding_id, sig_type):
    return conn.execute(
        "SELECT * FROM signals WHERE holding_id = ? AND type = ? ORDER BY id DESC LIMIT 1",
        (holding_id, sig_type),
    ).fetchone()


def resolve_notify(conn, symbol, condition, day=None):
    conn.execute(
        "UPDATE notify_state SET resolved = 1 WHERE day = ? AND symbol = ? AND condition = ?",
        (day or today(), symbol, condition),
    )


def save_snapshot(conn, day, mode, ladder, realized, unrealized, open_positions):
    conn.execute(
        """INSERT INTO equity_snapshots (date, mode, ladder, realized_pnl, unrealized_pnl, open_positions)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(date, mode, ladder) DO UPDATE SET
             realized_pnl = excluded.realized_pnl, unrealized_pnl = excluded.unrealized_pnl,
             open_positions = excluded.open_positions""",
        (day, mode, ladder, realized, unrealized, open_positions),
    )


def get_holding(conn, holding_id):
    return conn.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()


def update_holding(conn, holding_id, **fields):
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    conn.execute(f"UPDATE holdings SET {sets} WHERE id = :id", {**fields, "id": holding_id})


def get_signal(conn, signal_id):
    return conn.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()


def find_holding_by_signal(conn, signal_id):
    return conn.execute(
        "SELECT * FROM holdings WHERE buy_signal_id = ? AND mode = 'live'", (signal_id,)
    ).fetchone()


def signals_on(conn, day, mode=None):
    sql = "SELECT * FROM signals WHERE substr(ts, 1, 10) = ?"
    args = [day]
    if mode:
        sql += " AND mode = ?"
        args.append(mode)
    return conn.execute(sql + " ORDER BY ts", args).fetchall()


def closed_between(conn, start, end, mode, ladder):
    return conn.execute(
        """SELECT * FROM holdings WHERE status = 'closed' AND mode = ? AND ladder = ?
           AND exit_date BETWEEN ? AND ? ORDER BY exit_date""",
        (mode, ladder, start, end),
    ).fetchall()


def snapshots_between(conn, start, end, mode, ladder):
    return conn.execute(
        """SELECT * FROM equity_snapshots WHERE mode = ? AND ladder = ?
           AND date BETWEEN ? AND ? ORDER BY date""",
        (mode, ladder, start, end),
    ).fetchall()


def latest_bar_date(conn):
    row = conn.execute("SELECT MAX(date) AS d FROM daily_bars").fetchone()
    return row["d"]


def bar_dates(conn):
    return {r["date"] for r in conn.execute("SELECT DISTINCT date FROM daily_bars")}


def log_fetch(conn, day, market, rows):
    conn.execute(
        """INSERT INTO fetch_log (date, market, rows, fetched_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(date, market) DO UPDATE SET rows = excluded.rows, fetched_at = excluded.fetched_at""",
        (day, market, rows, now_ts()),
    )


def fetched(conn, day, market):
    row = conn.execute(
        "SELECT rows FROM fetch_log WHERE date = ? AND market = ?", (day, market)
    ).fetchone()
    return row is not None


def get_symbol(conn, symbol):
    return conn.execute("SELECT * FROM symbols WHERE symbol = ?", (symbol,)).fetchone()


def tradable_symbols(conn):
    return conn.execute(
        "SELECT * FROM symbols WHERE excluded_reason IS NULL ORDER BY symbol"
    ).fetchall()


if __name__ == "__main__":
    init_db()
    print(f"initialized {DB_PATH}")
