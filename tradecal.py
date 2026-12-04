import json
import logging
from datetime import date, timedelta

import config
import net
import sources

log = logging.getLogger(__name__)

CACHE = config.BASE_DIR / "data" / "holidays.json"
TRADING_WORDS = ("開始交易", "最後交易", "交易日")
_holidays = None


def parse_holidays(records):
    days = set()
    for rec in records:
        raw = sources.find_key(rec, ["Date", "日期"])
        name = (sources.find_key(rec, ["Name", "名稱"]) or "") + (sources.find_key(rec, ["Description", "說明"]) or "")
        if not raw:
            continue
        if any(word in name for word in TRADING_WORDS):
            continue
        try:
            days.add(config.from_roc(str(raw)).isoformat())
        except ValueError:
            log.warning("skip holiday date %s", raw)
    return days


def load_holidays(refresh=False):
    global _holidays
    if _holidays is not None and not refresh:
        return _holidays
    if CACHE.exists() and not refresh:
        cached = json.loads(CACHE.read_text(encoding="utf-8"))
        if cached.get("year") == config.today().year:
            _holidays = set(cached["days"])
            return _holidays
    try:
        days = parse_holidays(net.get_json(sources.TWSE_HOLIDAYS))
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({"year": config.today().year, "days": sorted(days)}), encoding="utf-8")
        _holidays = days
    except net.FetchError as exc:
        log.error("holiday fetch failed, weekdays only: %s", exc)
        _holidays = set()
    return _holidays


def is_trading_day(d: date):
    return d.weekday() < 5 and d.isoformat() not in load_holidays()


def next_trading_day(d: date):
    d = d + timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def trading_days_between(start: date, end: date):
    out = []
    d = start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out
