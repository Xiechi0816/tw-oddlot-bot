import logging
import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import config
import net
import sources

log = logging.getLogger(__name__)


def _clean(text):
    return " ".join(str(text).split())


def _hhmm(raw):
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if not digits or len(digits) > 6:
        return ""
    digits = digits.zfill(6)
    return f"{digits[:2]}:{digits[2:4]}"


def query_for(name, lookback_days):
    return f"{name} when:{lookback_days}d"


def _date(raw):
    try:
        return config.from_roc(str(raw))
    except (ValueError, TypeError):
        return None


def major_announcements(lookback_days=1):
    items, warnings = [], []
    since = config.today() - timedelta(days=lookback_days)
    for label, url in sources.MAJOR_NEWS:
        try:
            records = net.get_json(url)
        except net.FetchError as exc:
            warnings.append(f"{label} 重大訊息取得失敗：{exc}")
            continue
        for rec in records if isinstance(records, list) else []:
            code = sources.find_key(rec, sources.CODE_KEYS)
            title = sources.find_key(rec, ["主旨", "Subject", "subject"])
            day = _date(sources.find_key(rec, ["發言日期", "Date", "出表日期"]))
            if not code or not title:
                continue
            if day and day < since:
                continue
            items.append({
                "symbol": str(code).strip(),
                "title": _clean(title),
                "date": day.isoformat() if day else "",
                "time": _hhmm(sources.find_key(rec, ["發言時間", "Time"])),
                "source": "公開資訊觀測站",
                "level": "A",
            })
    return items, warnings


def google_news(query, whitelist, lookback_days=3, limit=8):
    url = sources.GOOGLE_NEWS.format(q=quote_plus(query))
    resp = net.get(url, headers={"Accept": "application/rss+xml, application/xml"})
    root = ET.fromstring(resp.content)
    since = config.now() - timedelta(days=lookback_days)
    out = []
    for item in root.iter("item"):
        source_el = item.find("source")
        source = (source_el.text or "").strip() if source_el is not None else ""
        if not any(w in source or source in w for w in whitelist if source):
            continue
        pub = item.findtext("pubDate")
        try:
            published = parsedate_to_datetime(pub).astimezone(config.TZ) if pub else None
        except (TypeError, ValueError):
            published = None
        if published and published < since:
            continue
        title = (item.findtext("title") or "").strip()
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        out.append({
            "title": title,
            "date": published.strftime("%Y-%m-%d %H:%M") if published else "",
            "source": source,
            "level": "B",
        })
        if len(out) >= limit:
            break
    return out


def news_for(symbol, name, cfg, announcements):
    a_items = [a for a in announcements if a["symbol"] == symbol]
    try:
        b_items = google_news(query_for(name, cfg["news"]["lookback_days"]), cfg["news"]["whitelist"],
                              cfg["news"]["lookback_days"], cfg["ai"]["max_news_per_symbol"])
    except (net.FetchError, ET.ParseError) as exc:
        raise NewsError(f"{symbol} Google 新聞取得失敗：{exc}") from exc
    return a_items + b_items


class NewsError(Exception):
    pass


def exdiv_events():
    events, warnings = [], []
    for label, url in sources.EXDIV:
        try:
            records = net.get_json(url)
        except net.FetchError as exc:
            warnings.append(f"{label} 除權息資料取得失敗：{exc}")
            continue
        for rec in records if isinstance(records, list) else []:
            code = sources.find_key(rec, sources.CODE_KEYS)
            day = _date(sources.find_key(rec, ["除權除息日期", "除權息日期", "除息交易日", "除權交易日", "ExDividendDate", "Date", "資料日期"]))
            cash = sources.find_key(rec, ["現金股利", "息值", "CashDividend", "除息金額"])
            if not code or not day:
                continue
            try:
                cash_value = float(str(cash).replace(",", "")) if cash not in (None, "") else None
            except ValueError:
                cash_value = None
            events.append({"symbol": str(code).strip(), "date": day.isoformat(), "cash": cash_value})
    return events, warnings
