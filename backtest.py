import copy
import json
import sqlite3
import sys

import numpy as np
import pandas as pd

import config
import db
import strategy

RESULT = config.BASE_DIR / "logs" / "backtest.json"
VARIANTS = [
    ("A 趨勢版", "A", {}),
    ("舊A 6%保本", "A", {"atr_mult": 2.0, "be_trigger": 0.06, "trail_activate": 0.06}),
    ("階梯版", "B", {"mode": "ladder", "time_exit_days": 20}),
]


def load(conn):
    syms = pd.read_sql_query("SELECT symbol, kind FROM symbols WHERE excluded_reason IS NULL", conn)
    bars = pd.read_sql_query("SELECT symbol, date, open, high, low, close, value FROM daily_bars", conn)
    bars = bars[bars["symbol"].isin(set(syms["symbol"]) | {"0050"})]
    frames = {}
    for col in ("open", "high", "low", "close", "value"):
        frames[col] = bars.pivot(index="date", columns="symbol", values=col).sort_index()
    adjust_actions(frames)
    close = frames["close"]
    for col in ("open", "high", "low"):
        frames[col] = frames[col].fillna(close)
    frames["value"] = frames["value"].fillna(0)
    frames["last"] = close.ffill()
    return frames, dict(zip(syms["symbol"], syms["kind"]))


def adjust_actions(frames, limit=0.11):
    close = frames["close"]
    prev = close.ffill().shift(1)
    ratio = close / prev
    ref = (frames["open"] / prev).where(frames["open"].notna(), ratio)
    factor = ref.where((ratio - 1).abs() > limit).fillna(1.0)
    mult = factor.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    for col in ("open", "high", "low", "close"):
        frames[col] = frames[col] * mult
    return int((factor != 1.0).sum().sum())


def wilder(series_df, n):
    return series_df.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def indicators(f, cfg):
    e = cfg["entry"]
    c = f["close"]
    out = {"ma_mid": c.rolling(e["ma_mid"]).mean(), "ma_long": c.rolling(e["ma_long"]).mean()}
    diff = c.diff()
    gain = wilder(diff.clip(lower=0), e["rsi_period"])
    loss = wilder((-diff).clip(lower=0), e["rsi_period"])
    out["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    prev = c.shift(1)
    tr = pd.concat([(f["high"] - f["low"]).stack(), (f["high"] - prev).abs().stack(), (f["low"] - prev).abs().stack()], axis=1).max(axis=1).unstack()
    out["atr"] = wilder(tr.reindex_like(c), cfg["exit_profile"]["A"]["atr_period"])
    out["avg_value"] = f["value"].rolling(e["liquidity_days"]).mean()
    return out


def picks_for(day, ind_, f, kinds, cfg):
    e = cfg["entry"]
    c = f["close"].loc[day]
    mm, ml, r, av = ind_["ma_mid"].loc[day], ind_["ma_long"].loc[day], ind_["rsi"].loc[day], ind_["avg_value"].loc[day]
    ok = (c > ml) & ((c / mm - 1).abs() <= e["band_pct"]) & (r >= e["rsi_min"]) & (r <= e["rsi_max"]) & (av >= e["min_value_proxy"])
    ok = ok.fillna(False)
    out = []
    for kind, slots in (("stock", e["stock_slots"]), ("etf", e["etf_slots"])):
        cands = [s for s in ok[ok].index if kinds.get(s) == kind]
        scored = []
        for s in cands:
            trend = min(max(mm[s] / ml[s] - 1, 0) / 0.10, 1.0)
            prox = 1 - abs(c[s] / mm[s] - 1) / e["band_pct"]
            mid, half = (e["rsi_min"] + e["rsi_max"]) / 2, (e["rsi_max"] - e["rsi_min"]) / 2
            scored.append((0.4 * trend + 0.4 * prox + 0.2 * (1 - abs(r[s] - mid) / half), s))
        out += [s for _, s in sorted(scored, reverse=True)[:slots]]
    return out


def market_ok(day, f, ind_, cfg):
    if not cfg["market_filter"]["enabled"]:
        return True
    sym = cfg["market_filter"]["symbol"]
    if sym not in f["close"].columns:
        return True
    ma = f["close"][sym].rolling(cfg["market_filter"]["ma"]).mean().loc[day]
    return bool(pd.isna(ma) or f["close"][sym].loc[day] > ma)


def run(f, ind_, kinds, cfg, ladder):
    import indicators as ind
    fees = cfg["fees"]
    cap = cfg["capital"]
    dates = list(f["close"].index)
    start = cfg["entry"]["ma_long"] + 1
    cash = float(cap["total"])
    positions, trades, equity = [], [], []
    pending = []
    for i in range(start, len(dates)):
        day = dates[i]
        o, h, l, c = f["open"].loc[day], f["high"].loc[day], f["low"].loc[day], f["close"].loc[day]
        prev = dates[i - 1]
        for s in pending:
            if len(positions) >= cap["max_positions"] or any(p["symbol"] == s for p in positions):
                continue
            px = o.get(s)
            mm, ml = ind_["ma_mid"].at[prev, s], ind_["ma_long"].at[prev, s]
            if pd.isna(px) or pd.isna(mm) or px <= ml or abs(px / mm - 1) > cfg["entry"]["band_pct"]:
                continue
            shares = strategy.position_shares(px, min(cap["per_position"], cash), cfg)
            if shares < 1:
                continue
            kind = kinds.get(s, "stock")
            atr = ind_["atr"].at[prev, s]
            stop = strategy.initial_stop(px, kind, cfg, ladder, None if pd.isna(atr) else atr)
            cash -= px * shares + ind.buy_fee(px * shares, fees)
            positions.append({"symbol": s, "kind": kind, "shares": shares, "cost": px, "stop": stop, "stage": 0,
                              "high": px, "entry": i, "entry_date": day})
        pending = []
        still = []
        for p in positions:
            s = p["symbol"]
            exit_px, reason = None, None
            if pd.isna(c.get(s)):
                still.append(p)
                continue
            if l[s] <= p["stop"]:
                exit_px, reason = min(o[s], p["stop"]), "STOP"
            else:
                p["high"] = max(p["high"], h[s])
                mm = ind_["ma_mid"].at[day, s]
                p["stage"], p["stop"] = strategy.update_stop(p["cost"], p["high"], p["kind"], p["stage"], p["stop"], cfg,
                                                             ladder, None if pd.isna(mm) else mm)
                held = i - p["entry"]
                if held >= strategy.time_exit_days(cfg, ladder) and p["stage"] < strategy.trail_stage(cfg, ladder, p["kind"]):
                    exit_px, reason = c[s], "TIME"
            if exit_px is None:
                still.append(p)
                continue
            fee, tax = ind.sell_cost(exit_px * p["shares"], p["kind"], fees)
            cash += exit_px * p["shares"] - fee - tax
            trades.append({"symbol": s, "entry_date": p["entry_date"], "exit_date": day, "reason": reason,
                           "days": i - p["entry"],
                           "net_pnl": ind.net_pnl(p["cost"], exit_px, p["shares"], p["kind"], fees)})
        positions = still
        last = f["last"].loc[day]
        equity.append(cash + sum(p["shares"] * last[p["symbol"]] for p in positions))
        if market_ok(day, f, ind_, cfg):
            pending = picks_for(day, ind_, f, kinds, cfg)
    eq = np.array(equity)
    peak = np.maximum.accumulate(eq) if len(eq) else eq
    stats = strategy.payoff_stats(trades)
    stats.update({
        "return": float(eq[-1] / cap["total"] - 1) if len(eq) else 0.0,
        "max_drawdown": float(((eq - peak) / peak).min()) if len(eq) else 0.0,
        "avg_days": float(np.mean([t["days"] for t in trades])) if trades else 0.0,
        "open_positions": len(positions),
        "period": [str(dates[start]), str(dates[-1])] if len(dates) > start else [],
    })
    return stats, trades


def benchmark(f, cfg):
    start = cfg["entry"]["ma_long"] + 1
    s = f["close"].get("0050")
    if s is None or len(s.dropna()) <= start:
        return None
    s = s.dropna()
    return float(s.iloc[-1] / s.iloc[start] - 1)


def main():
    cfg = config.load_settings()
    path = sys.argv[1] if len(sys.argv) > 1 else db.DB_PATH
    conn = sqlite3.connect(path)
    f, kinds = load(conn)
    ind_ = indicators(f, cfg)
    results = {"days": len(f["close"].index), "symbols": len(kinds), "benchmark_0050": benchmark(f, cfg), "runs": {}}
    for name, ladder, overrides in VARIANTS:
        for filt in (True, False):
            c = copy.deepcopy(cfg)
            c["market_filter"]["enabled"] = filt
            c["exit_profile"][ladder].update(overrides)
            stats, trades = run(f, ind_, kinds, c, ladder)
            results["runs"][name + ("＋大盤濾網" if filt else "")] = stats
    RESULT.parent.mkdir(exist_ok=True)
    RESULT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"資料 {results['days']} 天、{results['symbols']} 檔；同期 0050 買進持有 {results['benchmark_0050']}")
    print(f"{'版本':<18}{'筆數':>6}{'勝率':>8}{'賺賠比':>8}{'報酬':>9}{'最大回撤':>9}{'平均持有天':>10}")
    for name, s in results["runs"].items():
        wr = f"{s['win_rate']:.0%}" if s["win_rate"] is not None else "-"
        po = f"{s['payoff']:.2f}" if s["payoff"] is not None else "-"
        print(f"{name:<18}{s['trades']:>6}{wr:>8}{po:>8}{s['return']:>9.1%}{s['max_drawdown']:>9.1%}{s['avg_days']:>10.1f}")
    print(f"完整結果：{RESULT}")


if __name__ == "__main__":
    main()
