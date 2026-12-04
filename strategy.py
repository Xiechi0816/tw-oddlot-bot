import math

import indicators as ind


def profile(cfg, ladder):
    return cfg["exit_profile"][ladder]


def is_trend(cfg, ladder):
    return profile(cfg, ladder)["mode"] == "trend"


def uses_market_filter(cfg, ladder):
    return not profile(cfg, ladder).get("ignore_market_filter", False)


def ladder_name(cfg, ladder):
    base = "趨勢版" if is_trend(cfg, ladder) else "階梯版"
    return base if uses_market_filter(cfg, ladder) else base + "（不看大盤）"


def stages(cfg, ladder, kind):
    return cfg["ladder"][ladder][kind]


def initial_stop(cost, kind, cfg, ladder=None, atr=None):
    if ladder and is_trend(cfg, ladder) and atr:
        p = profile(cfg, ladder)
        dist = min(max(p["atr_mult"] * atr / cost, p["min_stop_pct"]), p["max_stop_pct"])
        return ind.round_tick(cost * (1 - dist), kind, "down")
    return ind.round_tick(cost * (1 - cfg["initial_stop"][kind]), kind, "down")


def trail_stage(cfg, ladder, kind):
    return 2 if is_trend(cfg, ladder) else len(stages(cfg, ladder, kind))


def time_exit_days(cfg, ladder):
    return profile(cfg, ladder)["time_exit_days"]


def update_stop(cost, high, kind, stage, stop, cfg, ladder, ma_mid=None):
    if not is_trend(cfg, ladder):
        return ladder_update(cost, high, kind, stage, stop, cfg, ladder)
    p = profile(cfg, ladder)
    gain = high / cost - 1
    new_stage, candidate = stage, stop
    if gain >= p["be_trigger"]:
        new_stage = max(new_stage, 1)
        candidate = max(candidate, ind.round_tick(cost * (1 + p["be_lock"]), kind, "down"))
    if gain >= p["trail_activate"] and ma_mid:
        new_stage = max(new_stage, 2)
        candidate = max(candidate, ind.round_tick(ma_mid * (1 - p["ma_buffer"]), kind, "down"))
    return new_stage, max(stop, candidate)


def market_ok(bars, cfg):
    f = cfg["market_filter"]
    if not f["enabled"]:
        return True, None
    closes = [b["close"] for b in bars]
    ma = ind.sma(closes, f["ma"])
    if ma is None:
        return True, None
    return closes[-1] > ma, (closes[-1], ma)


def stop_text(cfg, ladder, kind):
    if is_trend(cfg, ladder):
        p = profile(cfg, ladder)
        return f"ATR 停損；漲 {p['be_trigger']:.0%} 後保本，之後跌破 20 日線出場"
    return "鎖利階梯 " + " → ".join(f"+{s['trigger']:.0%}" for s in stages(cfg, ladder, kind))


def ladder_update(cost, high, kind, stage, stop, cfg, ladder):
    gain = high / cost - 1
    new_stage = stage
    candidate = stop
    for i, s in enumerate(stages(cfg, ladder, kind), 1):
        if gain >= s["trigger"]:
            new_stage = max(new_stage, i)
    if new_stage > 0:
        s = stages(cfg, ladder, kind)[new_stage - 1]
        raw = cost * (1 + s["value"]) if s["kind"] == "fixed" else high * (1 - s["value"])
        candidate = ind.round_tick(raw, kind, "down")
    return new_stage, max(stop, candidate)


def exit_check(price, stop, cfg):
    if price is None:
        return None
    if price <= stop:
        return "STOP"
    if price <= stop * (1 + cfg["exit"]["warn_pct"]):
        return "STOP_WARN"
    return None


def position_shares(price, budget, cfg):
    if not price or price <= 0 or budget <= 0:
        return 0
    per_share = price * (1 + cfg["fees"]["fee_rate"] * cfg["fees"]["discount"])
    shares = math.floor(budget / per_share)
    while shares > 0 and shares * price + ind.buy_fee(shares * price, cfg["fees"]) > budget:
        shares -= 1
    return shares


def entry_check(quote, m, kind, cfg):
    e = cfg["entry"]
    price = quote.last or quote.ask
    if price is None:
        return False, "沒有零股成交價", None
    if m["ma_long"] is None or m["ma_mid"] is None:
        return False, "均線資料不足", None
    if price <= m["ma_long"]:
        return False, "跌破 60 日線", None
    if abs(price / m["ma_mid"] - 1) > e["band_pct"]:
        return False, "不在 20 日線附近", None
    spread = quote.spread_pct
    if spread is not None and spread > e["max_spread_pct"]:
        return False, f"零股價差過大 {spread:.1%}", None
    limit = quote.ask or price
    return True, "60 日線之上，回檔至 20 日線附近", ind.round_tick(limit, kind, "up")


def sell_flags(price, m, daily_flags, market_drop):
    flags = list(daily_flags)
    if price and m and m.get("ma_exit") and price < m["ma_exit"]:
        flags.append("跌破 10 日線")
    if market_drop:
        flags.append("大盤急跌")
    return flags


def daily_flags_for(m, cfg):
    flags = []
    if not m:
        return flags
    x = cfg["exit"]
    if m["rsi"] is not None and m["rsi_prev"] is not None:
        if m["rsi_prev"] >= x["rsi_hot"] and m["rsi"] <= m["rsi_prev"] - x["rsi_drop"]:
            flags.append("RSI 過熱後回落")
    if m["close"] >= m["high_n"] and m["avg_volume"] and m["volume"] < x["vol_shrink"] * m["avg_volume"]:
        flags.append("創高但量縮")
    return flags


def equity(holdings, last_prices, realized, cfg):
    unrealized = 0.0
    invested = 0.0
    for h in holdings:
        invested += h["cost"] * h["shares"]
        price = last_prices.get(h["symbol"])
        if price:
            unrealized += ind.net_pnl(h["cost"], price, h["shares"], h["kind"], cfg["fees"])
    cash = cfg["capital"]["total"] + realized - invested
    return {"unrealized": round(unrealized, 2), "invested": invested, "cash": cash,
            "total_pnl": round(realized + unrealized, 2)}


def payoff_stats(closed):
    closed = [h for h in closed if h["net_pnl"] is not None]
    wins = [h["net_pnl"] for h in closed if h["net_pnl"] > 0]
    losses = [-h["net_pnl"] for h in closed if h["net_pnl"] <= 0]
    n = len(closed)
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = sum(losses) / len(losses) if losses else 0
    return {
        "trades": n,
        "win_rate": len(wins) / n if n else None,
        "payoff": (avg_win / avg_loss) if avg_loss else None,
        "pnl": round(sum(h["net_pnl"] for h in closed), 2),
    }
