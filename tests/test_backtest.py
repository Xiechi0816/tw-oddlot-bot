import math
import sqlite3

import backtest as bt
import db
from conftest import legacy, seed


def test_backtest_runs_and_profits_in_uptrend(cfg, dbpath, clock):
    cfg = legacy(cfg)
    seed(dbpath, clock)
    with db.connect(dbpath) as conn:
        rows = conn.execute("SELECT date FROM daily_bars WHERE symbol = '2330' ORDER BY date").fetchall()
        for i, r in enumerate(rows):
            c = 100 + 0.3 * i + 3 * math.sin(i / 3)
            conn.execute("UPDATE daily_bars SET open = ?, high = ?, low = ?, close = ? WHERE symbol = '2330' AND date = ?",
                         (c, c * 1.003, c * 0.997, c, r["date"]))
    f, kinds = bt.load(sqlite3.connect(dbpath))
    ind_ = bt.indicators(f, cfg)
    for ladder in ("A", "B"):
        stats, trades = bt.run(f, ind_, kinds, cfg, ladder)
        assert stats["period"]
        assert all(t["symbol"] == "2330" for t in trades)
    stats_a, _ = bt.run(f, ind_, kinds, cfg, "A")
    stats_b, trades_b = bt.run(f, ind_, kinds, cfg, "B")
    assert stats_a["return"] > 0 and stats_a["open_positions"] == 1
    assert len(trades_b) == 1 and stats_b["return"] > 0
