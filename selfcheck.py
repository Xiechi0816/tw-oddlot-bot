import json
import sys
import time

import ai
import config
import daily_data
import market
import net
import news
import sources
import tradecal

RESULTS = []


def check(name, fn):
    start = time.time()
    try:
        detail = fn()
        RESULTS.append((name, "OK", detail))
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        RESULTS.append((name, "FAIL", detail))
    print(f"[{RESULTS[-1][1]}] {name} ({time.time() - start:.1f}s)\n    {str(RESULTS[-1][2])[:600]}\n", flush=True)


def last_trading_day():
    d = config.today()
    while not tradecal.is_trading_day(d) or (d == config.today() and config.now().hour < 15):
        d = d.fromordinal(d.toordinal() - 1)
    return d


def keys_of(records):
    if isinstance(records, list) and records:
        return {"count": len(records), "keys": list(records[0].keys()), "sample": records[0]}
    return {"type": type(records).__name__, "preview": str(records)[:300]}


def main():
    cfg = config.load_settings()
    secrets = config.load_secrets()
    day = last_trading_day()
    print(f"selfcheck {config.now():%Y-%m-%d %H:%M} 測試資料日 {day}\n")

    check("holidays", lambda: {"count": len(tradecal.load_holidays(refresh=True)), "sample": sorted(tradecal.load_holidays())[:5]})
    check("twse_daily", lambda: (lambda rows: {"rows": len(rows), "sample": rows[:2]})(daily_data.fetch_twse_day(day)))
    check("tpex_daily", lambda: (lambda rows: {"rows": len(rows), "sample": rows[:2]})(daily_data.fetch_tpex_day(day)))
    for label, url in sources.EXCLUSIONS + sources.MAJOR_NEWS + sources.EXDIV:
        check(f"raw {label} {url.rsplit('/', 1)[-1]}", lambda url=url: keys_of(net.get_json(url)))
    check("exclusions_parsed", lambda: (lambda r: {"count": len(r[0]), "sample": list(r[0].items())[:5], "warnings": r[1]})(daily_data.fetch_exclusions()))
    check("major_news_parsed", lambda: (lambda r: {"count": len(r[0]), "sample": r[0][:3], "warnings": r[1]})(news.major_announcements(3)))
    check("exdiv_parsed", lambda: (lambda r: {"count": len(r[0]), "sample": r[0][:3], "warnings": r[1]})(news.exdiv_events()))
    check("google_news_2330", lambda: news.google_news(news.query_for("台積電", 3), cfg["news"]["whitelist"], 3, 5))
    check("google_news_0050", lambda: news.google_news(news.query_for("元大台灣50", 7), cfg["news"]["whitelist"], 7, 5))
    check("google_news_raw_sources", lambda: raw_google_sources())

    if secrets.fugle_key:
        check("fugle_oddlot_vs_regular", lambda: compare(market.FugleProvider(secrets.fugle_key), "2330", "TWSE"))
        check("fugle_oddlot_small", lambda: compare(market.FugleProvider(secrets.fugle_key), "2603", "TWSE"))
        check("fugle_index", lambda: market.FugleProvider(secrets.fugle_key).index_change(cfg["market"]["index_symbol"]))
        check("fugle_raw_oddlot", lambda: raw_fugle(secrets.fugle_key, "2330"))
    else:
        RESULTS.append(("fugle", "SKIP", "FUGLE_API_KEY 未設定"))
    check("mis_oddlot_vs_regular", lambda: compare(market.MisProvider(), "2330", "TWSE"))
    check("mis_index", lambda: market.MisProvider().index_change("t00"))

    if secrets.gemini_key:
        items = [{"level": "B", "source": "中央社", "date": "2026-12-04", "title": "台積電 11 月營收創同期新高"}]
        check("gemini_buy_check", lambda: ai.buy_check("2330", "台積電", items, cfg, secrets.gemini_key))
    else:
        RESULTS.append(("gemini", "SKIP", "GEMINI_API_KEY 未設定"))

    if secrets.telegram_token:
        check("telegram_getme", lambda: net.get_json(f"https://api.telegram.org/bot{secrets.telegram_token}/getMe")["result"]["username"])
        if secrets.telegram_chat_id:
            check("telegram_send", lambda: net.get_json(
                f"https://api.telegram.org/bot{secrets.telegram_token}/sendMessage",
                params={"chat_id": secrets.telegram_chat_id, "text": "✅ 自檢訊息：bot 可以傳訊息給你"})["ok"])
    else:
        RESULTS.append(("telegram", "SKIP", "TELEGRAM_BOT_TOKEN 未設定"))

    print("\n==== 摘要 ====")
    for name, status, _ in RESULTS:
        print(f"{status:5} {name}")
    out = config.BASE_DIR / "logs" / "selfcheck.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps([{"name": n, "status": s, "detail": str(d)[:2000]} for n, s, d in RESULTS], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完整結果：{out}")
    return 0 if all(s != "FAIL" for _, s, _ in RESULTS) else 1


def compare(provider, symbol, mkt):
    odd = provider.quote(symbol, mkt, oddlot=True)
    reg = provider.quote(symbol, mkt, oddlot=False)
    same = (odd.last, odd.bid, odd.ask) == (reg.last, reg.bid, reg.ask)
    return {"oddlot": odd.__dict__, "regular": reg.__dict__,
            "identical": same, "note": "完全相同代表可能沒拿到零股報價（盤中才有意義）" if same else "零股與整股不同，正常"}


def raw_fugle(key, symbol):
    data = market.FugleProvider(key).raw(symbol, oddlot=True)
    return {k: data[k] for k in list(data)[:25]} if isinstance(data, dict) else data


def raw_google_sources():
    import xml.etree.ElementTree as ET
    from urllib.parse import quote_plus
    resp = net.get(sources.GOOGLE_NEWS.format(q=quote_plus(news.query_for("台積電", 3))))
    root = ET.fromstring(resp.content)
    found = {}
    for item in root.iter("item"):
        s = item.find("source")
        if s is not None:
            found[s.text] = found.get(s.text, 0) + 1
    return found


if __name__ == "__main__":
    sys.exit(main())
