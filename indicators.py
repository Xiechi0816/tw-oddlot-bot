import math


def sma(values, n):
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for prev, cur in zip(closes[:-1], closes[1:]):
        diff = cur - prev
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def atr(bars, period=14):
    if len(bars) < period + 1:
        return None
    trs = []
    for prev, cur in zip(bars[:-1], bars[1:]):
        high = cur["high"] if cur["high"] is not None else cur["close"]
        low = cur["low"] if cur["low"] is not None else cur["close"]
        pc = prev["close"]
        trs.append(max(high - low, abs(high - pc), abs(low - pc)))
    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def buy_fee(amount, fees):
    if amount <= 0:
        return 0
    return max(fees["fee_min"], math.floor(amount * fees["fee_rate"] * fees["discount"]))


def sell_cost(amount, kind, fees):
    if amount <= 0:
        return 0, 0
    fee = max(fees["fee_min"], math.floor(amount * fees["fee_rate"] * fees["discount"]))
    tax_rate = fees["tax_etf"] if kind == "etf" else fees["tax_stock"]
    tax = math.floor(amount * tax_rate)
    return fee, tax


def net_pnl(cost, exit_price, shares, kind, fees, buy_fee_included=False):
    buy_amount = round(cost * shares, 2)
    sell_amount = math.floor(exit_price * shares + 1e-6)
    fee, tax = sell_cost(sell_amount, kind, fees)
    paid = buy_amount if buy_fee_included else buy_amount + buy_fee(buy_amount, fees)
    return round(sell_amount - fee - tax - paid, 2)


TICKS = [(10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0), (float("inf"), 5.0)]
ETF_TICKS = [(50, 0.01), (float("inf"), 0.05)]


def tick_size(price, kind="stock"):
    for limit, size in (ETF_TICKS if kind == "etf" else TICKS):
        if price < limit:
            return size
    return TICKS[-1][1]


def round_tick(price, kind="stock", direction="down"):
    size = tick_size(price, kind)
    steps = price / size
    steps = math.floor(steps + 1e-9) if direction == "down" else math.ceil(steps - 1e-9)
    return round(steps * size, 2)
