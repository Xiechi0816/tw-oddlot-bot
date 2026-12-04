import logging
import re
import time
from datetime import date, timedelta

import config
import db
import indicators as ind
import net
import sources
import tradecal

log = logging.getLogger(__name__)

STOCK_RE = re.compile(r"^[1-9]\d{3}$")
ETF_RE = re.compile(r"^00\d{2,4}A?$")
ETF_NAME_BLOCK = ("債", "正2", "反1", "反向", "槓桿", "期", "美元", "原油", "黃金", "VIX")


def num(text):
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = re.sub(r"<[^>]+>", "", str(text)).replace(",", "").strip()
    if s in ("", "--", "---", "X", "除權息", "除權", "除息"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def classify(symbol, name):
    if STOCK_RE.match(symbol):
        if symbol.startswith("91"):
            return None, "存託憑證"
        return "stock", None
    if ETF_RE.match(symbol):
        if any(word in name for word in ETF_NAME_BLOCK):
            return None, "非原型股票ETF"
        return "etf", None
    return None, "非普通股或原型ETF"


def pick_table(payload, must_have):
    tables = payload.get("tables")
    if tables is None and "fields" in payload:
        tables = [payload]
    if tables is None and "aaData" in payload:
        return None, payload["aaData"]
    for table in tables or []:
        fields = table.get("fields") or []
        if all(any(m in f for f in fields) for m in must_have):
            return fields, table.get("data") or []
    return None, []


def field_index(fields, *names):
    for name in names:
        for i, f in enumerate(fields):
            if name in f:
                return i
    return None


def rows_from_table(fields, data, market, positions=None):
    if fields:
        idx = {
            "symbol": field_index(fields, "證券代號", "代號"),
            "name": field_index(fields, "證券名稱", "名稱"),
            "volume": field_index(fields, "成交股數"),
            "value": field_index(fields, "成交金額"),
            "open": field_index(fields, "開盤"),
            "high": field_index(fields, "最高"),
            "low": field_index(fields, "最低"),
            "close": field_index(fields, "收盤"),
        }
    else:
        idx = positions
    if idx is None or idx["symbol"] is None or idx["close"] is None:
        raise ValueError(f"{market} table layout not recognised: {fields}")
    out = []
    for row in data:
        symbol = str(row[idx["symbol"]]).strip()
        close = num(row[idx["close"]])
        if not symbol or close is None:
            continue
        out.append({
            "symbol": symbol,
            "name": str(row[idx["name"]]).strip() if idx["name"] is not None else symbol,
            "market": market,
            "open": num(row[idx["open"]]) if idx["open"] is not None else None,
            "high": num(row[idx["high"]]) if idx["high"] is not None else None,
            "low": num(row[idx["low"]]) if idx["low"] is not None else None,
            "close": close,
            "volume": int(num(row[idx["volume"]]) or 0) if idx["volume"] is not None else None,
            "value": int(num(row[idx["value"]]) or 0) if idx["value"] is not None else None,
        })
    return out


TPEX_OLD_POSITIONS = {"symbol": 0, "name": 1, "close": 2, "open": 4, "high": 5, "low": 6, "volume": 7, "value": 8}


class WrongDate(net.FetchError):
    pass


def payload_date(payload):
    raw = payload.get("date") if isinstance(payload, dict) else None
    if not raw:
        tables = payload.get("tables") if isinstance(payload, dict) else None
        if isinstance(tables, list) and tables and isinstance(tables[0], dict):
            raw = tables[0].get("date")
    if not raw:
        return None
    try:
        return config.from_roc(str(raw))
    except ValueError:
        return None


def check_date(payload, d, market):
    got = payload_date(payload)
    if got is not None and got != d:
        raise WrongDate(f"{market} 要求 {d} 但回傳 {got}")


def fetch_twse_day(d: date):
    payload = net.get_json(sources.TWSE_DAILY.format(ymd=d.strftime("%Y%m%d")))
    if payload.get("stat") not in ("OK", None):
        return []
    check_date(payload, d, "TWSE")
    fields, data = pick_table(payload, ["證券代號", "收盤價"])
    if not data:
        return []
    return rows_from_table(fields, data, "TWSE")


def fetch_tpex_day(d: date):
    errors = []
    for template in sources.TPEX_DAILY:
        url = template.format(ad=d.strftime("%Y/%m/%d"), roc=config.to_roc(d))
        try:
            payload = net.get_json(url)
            check_date(payload, d, "TPEX")
        except (net.FetchError, WrongDate) as exc:
            errors.append(str(exc))
            continue
        fields, data = pick_table(payload, ["代號", "收盤"])
        if not data:
            if payload.get("stat") in ("ok", "OK") or "aaData" in payload or "tables" in payload:
                return []
            continue
        return rows_from_table(fields, data, "TPEX", None if fields else TPEX_OLD_POSITIONS)
    raise net.FetchError("; ".join(errors) or "tpex no usable source")


def fetch_exclusions():
    reasons, warnings = {}, []
    for label, url in sources.EXCLUSIONS:
        try:
            records = net.get_json(url)
        except net.FetchError as exc:
            warnings.append(f"{label} 取得失敗：{exc}")
            continue
        for rec in records if isinstance(records, list) else []:
            code = sources.find_key(rec, sources.CODE_KEYS)
            if code:
                reasons[str(code).strip()] = label
    return reasons, warnings


def ingest_day(conn, d: date, exclusions=None, gap=2.5):
    day = d.isoformat()
    total = 0
    for market, fetch in (("TWSE", fetch_twse_day), ("TPEX", fetch_tpex_day)):
        if db.fetched(conn, day, market):
            continue
        rows = fetch(d)
        time.sleep(gap)
        symbols, bars = [], []
        for r in rows:
            kind, reason = classify(r["symbol"], r["name"])
            if exclusions and r["symbol"] in exclusions:
                reason = exclusions[r["symbol"]]
            symbols.append({"symbol": r["symbol"], "name": r["name"], "market": market,
                            "kind": kind or "stock", "excluded_reason": reason})
            if kind:
                bars.append({k: r[k] for k in ("symbol", "open", "high", "low", "close", "volume", "value")} | {"date": day})
        if rows:
            db.upsert_symbols(conn, symbols)
            db.upsert_bars(conn, bars)
        db.log_fetch(conn, day, market, len(rows))
        total += len(rows)
    return total


def backfill(conn, cfg, end: date = None, progress=None):
    end = end or config.today()
    start = end - timedelta(days=cfg["entry"]["backfill_calendar_days"])
    days = tradecal.trading_days_between(start, end)
    for i, d in enumerate(days):
        try:
            ingest_day(conn, d)
            conn.commit()
        except net.FetchError as exc:
            log.error("backfill %s failed: %s", d, exc)
        if progress:
            progress(i + 1, len(days), d)


def metrics(bars, cfg):
    closes = [b["close"] for b in bars]
    if len(closes) < cfg["entry"]["ma_long"]:
        return None
    n = cfg["entry"]["liquidity_days"]
    values = [b["value"] or 0 for b in bars[-n:]]
    odd = [b["oddlot_value"] for b in bars[-n:] if b["oddlot_value"] is not None]
    vols = [b["volume"] or 0 for b in bars[-n:]]
    period = cfg["entry"]["rsi_period"]
    return {
        "date": bars[-1]["date"],
        "close": closes[-1],
        "ma_mid": ind.sma(closes, cfg["entry"]["ma_mid"]),
        "ma_long": ind.sma(closes, cfg["entry"]["ma_long"]),
        "ma_exit": ind.sma(closes, cfg["exit"]["ma_exit"]),
        "rsi": ind.rsi(closes, period),
        "rsi_prev": ind.rsi(closes[:-1], period),
        "atr": ind.atr(bars[-(period * 3):], period),
        "avg_value": sum(values) / len(values) if values else 0,
        "avg_oddlot": sum(odd) / len(odd) if len(odd) >= n * 0.75 else None,
        "volume": bars[-1]["volume"] or 0,
        "avg_volume": sum(vols) / len(vols) if vols else 0,
        "high_n": max(closes[-n:]),
    }


def liquid_enough(m, cfg):
    if m["avg_oddlot"] is not None:
        return m["avg_oddlot"] >= cfg["entry"]["min_oddlot_value"]
    return m["avg_value"] >= cfg["entry"]["min_value_proxy"]


def entry_ok(m, cfg):
    e = cfg["entry"]
    if None in (m["ma_mid"], m["ma_long"], m["rsi"]):
        return False
    if m["close"] <= m["ma_long"]:
        return False
    if abs(m["close"] / m["ma_mid"] - 1) > e["band_pct"]:
        return False
    if not (e["rsi_min"] <= m["rsi"] <= e["rsi_max"]):
        return False
    return liquid_enough(m, cfg)


def score(m, cfg):
    e = cfg["entry"]
    trend = min(max(m["ma_mid"] / m["ma_long"] - 1, 0) / 0.10, 1.0)
    proximity = 1 - abs(m["close"] / m["ma_mid"] - 1) / e["band_pct"]
    mid = (e["rsi_min"] + e["rsi_max"]) / 2
    half = (e["rsi_max"] - e["rsi_min"]) / 2
    rsi_fit = 1 - abs(m["rsi"] - mid) / half
    return round(0.4 * trend + 0.4 * proximity + 0.2 * rsi_fit, 4)


def screen(conn, cfg):
    picks = {"stock": [], "etf": []}
    for sym in db.tradable_symbols(conn):
        bars = db.get_bars(conn, sym["symbol"], limit=cfg["entry"]["ma_long"] + 40)
        m = metrics(bars, cfg)
        if m is None or not entry_ok(m, cfg):
            continue
        picks[sym["kind"]].append({"symbol": sym["symbol"], "kind": sym["kind"], "score": score(m, cfg)})
    out = []
    for kind, slots in (("stock", cfg["entry"]["stock_slots"]), ("etf", cfg["entry"]["etf_slots"])):
        out.extend(sorted(picks[kind], key=lambda r: r["score"], reverse=True)[:slots])
    for rank, row in enumerate(out, 1):
        row["rank"] = rank
    return out


def run_after_close(conn, cfg, d: date = None):
    d = d or config.today()
    warnings = []
    exclusions, ex_warn = fetch_exclusions()
    warnings += ex_warn
    already = all(db.fetched(conn, d.isoformat(), m) for m in ("TWSE", "TPEX"))
    if tradecal.is_trading_day(d) and not already:
        try:
            count = ingest_day(conn, d, exclusions)
            if count == 0:
                warnings.append(f"{d} 沒有抓到收盤資料")
        except net.FetchError as exc:
            warnings.append(f"{d} 收盤資料抓取失敗：{exc}")
    if exclusions:
        for code, reason in exclusions.items():
            conn.execute("UPDATE symbols SET excluded_reason = ? WHERE symbol = ?", (reason, code))
    picks = screen(conn, cfg)
    target = tradecal.next_trading_day(d).isoformat()
    db.save_watchlist(conn, target, picks)
    return target, picks, warnings
