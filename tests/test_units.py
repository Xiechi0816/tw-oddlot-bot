import ai
import daily_data
import indicators as ind
import strategy


def test_sma_rsi():
    assert ind.sma([1, 2, 3, 4], 2) == 3.5
    assert ind.sma([1], 2) is None
    assert ind.rsi(list(range(1, 30))) == 100.0
    flat = ind.rsi([10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11])
    assert 40 < flat < 60


def test_fees(cfg):
    f = cfg["fees"]
    assert ind.buy_fee(2100, f) == 20
    assert ind.buy_fee(100000, f) == 142
    assert ind.sell_cost(10000, "stock", f) == (20, 30)
    assert ind.sell_cost(10000, "etf", f)[1] == 10
    assert ind.net_pnl(100, 100, 50, "stock", f) < 0


def test_pnl_matches_yuanta_app(cfg):
    f = cfg["fees"]
    rows = [(round(22024 / 233, 6), 96.40, 233, "etf", 383), (round(9332 / 5, 6), 1900.0, 5, "stock", 120), (round(6515 / 7, 6), 920.0, 7, "stock", -114)]
    got = [round(ind.net_pnl(c, p, n, k, f, buy_fee_included=True)) for c, p, n, k, _ in rows]
    assert got == [r[4] for r in rows] and sum(got) == 389


def test_ticks():
    assert ind.round_tick(105.67, "stock", "down") == 105.5
    assert ind.round_tick(9.876, "stock", "down") == 9.87
    assert ind.round_tick(1052.3, "stock", "up") == 1055.0
    assert ind.round_tick(150.07, "etf", "down") == 150.05


def test_ladder_b_stock(cfg):
    st, stop = strategy.ladder_update(100, 103, "stock", 0, 94, cfg, "B")
    assert (st, stop) == (0, 94)
    st, stop = strategy.ladder_update(100, 104, "stock", st, stop, cfg, "B")
    assert (st, stop) == (1, 101)
    st, stop = strategy.ladder_update(100, 107, "stock", st, stop, cfg, "B")
    assert (st, stop) == (2, 104)
    st, stop = strategy.ladder_update(100, 110, "stock", st, stop, cfg, "B")
    assert (st, stop) == (3, 105.5)
    st, stop = strategy.ladder_update(100, 105, "stock", st, stop, cfg, "B")
    assert (st, stop) == (3, 105.5)
    assert strategy.ladder_update(100, 103, "etf", 0, 96, cfg, "B") == (1, 100.5)


def test_trend_profile(cfg):
    assert strategy.initial_stop(100, "stock", cfg, "A", atr=1.0) == 96
    assert strategy.initial_stop(100, "stock", cfg, "A", atr=2.0) == 94
    assert strategy.initial_stop(100, "stock", cfg, "A", atr=3.0) == 91
    assert strategy.initial_stop(100, "stock", cfg, "A", atr=8.0) == 90
    assert strategy.update_stop(100, 109, "stock", 0, 91, cfg, "A", ma_mid=99) == (0, 91)
    assert strategy.update_stop(100, 110, "stock", 0, 91, cfg, "A", ma_mid=99) == (2, 101)
    assert strategy.update_stop(100, 115, "stock", 2, 101, cfg, "A", ma_mid=106) == (2, 104.5)
    assert strategy.update_stop(100, 115, "stock", 2, 104.5, cfg, "A", ma_mid=103) == (2, 104.5)
    assert strategy.trail_stage(cfg, "A", "stock") == 2 and strategy.time_exit_days(cfg, "A") == 60


def test_market_filter(cfg):
    up = [{"close": 100 + i} for i in range(70)]
    down = [{"close": 200 - i} for i in range(70)]
    assert strategy.market_ok(up, cfg)[0] is True
    assert strategy.market_ok(down, cfg)[0] is False
    assert strategy.market_ok(up[:10], cfg) == (True, None)


def test_atr():
    bars = [{"close": 10, "high": 11, "low": 9} for _ in range(20)]
    assert abs(ind.atr(bars, 14) - 2.0) < 1e-9
    assert ind.atr(bars[:5], 14) is None


def test_initial_stop_and_exit(cfg):
    assert strategy.initial_stop(100, "stock", cfg) == 94
    assert strategy.initial_stop(100, "etf", cfg) == 96
    assert strategy.exit_check(94, 94, cfg) == "STOP"
    assert strategy.exit_check(94.5, 94, cfg) == "STOP_WARN"
    assert strategy.exit_check(96, 94, cfg) is None


def test_position_shares(cfg):
    n = strategy.position_shares(1050, 5000, cfg)
    assert n == 4
    assert n * 1050 + ind.buy_fee(n * 1050, cfg["fees"]) <= 5000
    assert strategy.position_shares(6000, 5000, cfg) == 0


def test_classify():
    assert daily_data.classify("2330", "台積電") == ("stock", None)
    assert daily_data.classify("0050", "元大台灣50") == ("etf", None)
    assert daily_data.classify("006208", "富邦台50") == ("etf", None)
    assert daily_data.classify("00400A", "主動國泰動能高息") == ("etf", None)
    assert daily_data.classify("00631L", "元大台灣50正2")[0] is None
    assert daily_data.classify("00679B", "元大美債20年")[0] is None
    assert daily_data.classify("00687B", "國泰20年美債")[0] is None
    assert daily_data.classify("00632R", "元大台灣50反1")[0] is None
    assert daily_data.classify("9103", "美德醫療-DR")[0] is None
    assert daily_data.classify("030001", "權證")[0] is None


def test_parse_twse_tables():
    payload = {"stat": "OK", "tables": [
        {"title": "大盤", "fields": ["指數", "收盤指數"], "data": [["發行量加權", "23,000"]]},
        {"title": "每日收盤行情", "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌(+/-)"],
         "data": [["2330", "台積電", "30,000,000", "50,000", "31,500,000,000", "1,045.00", "1,055.00", "1,040.00", "1,050.00", "<p style= color:red>+</p>"],
                  ["1234", "停牌股", "0", "0", "0", "--", "--", "--", "--", ""]]}]}
    fields, data = daily_data.pick_table(payload, ["證券代號", "收盤價"])
    rows = daily_data.rows_from_table(fields, data, "TWSE")
    assert len(rows) == 1
    assert rows[0]["close"] == 1050.0 and rows[0]["value"] == 31_500_000_000


TPEX_FIELDS = ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "成交股數", "成交金額(元)", "成交筆數", "最後揭示買價", "最後揭示買量<br>(張數)", "最後揭示賣價", "最後揭示賣量<br>(張數)", "發行股數", "次日漲停價", "次日跌停價"]


def tpex_payload(date_text, close):
    return {"date": date_text, "stat": "ok", "tables": [{"title": "上櫃股票每日收盤行情(不含定價)", "date": "115/12/03",
            "fields": TPEX_FIELDS, "data": [["6488", "環球晶", close, "+37.00", "570.00", "608.00", "570.00", "8,137,000", "4,840,444,000", "6,678"]]}]}


def test_parse_tpex_current_layout():
    fields, data = daily_data.pick_table(tpex_payload("20261203", "602.00"), ["代號", "收盤"])
    rows = daily_data.rows_from_table(fields, data, "TPEX")
    assert rows[0] == {"symbol": "6488", "name": "環球晶", "market": "TPEX", "open": 570.0, "high": 608.0,
                       "low": 570.0, "close": 602.0, "volume": 8137000, "value": 4840444000}


def test_wrong_date_rejected(monkeypatch):
    from datetime import date
    calls = []

    def fake(url, **k):
        calls.append(url)
        return tpex_payload("20261204", "578.00") if "otc?date" in url else tpex_payload("20261203", "602.00")

    monkeypatch.setattr(daily_data.net, "get_json", fake)
    rows = daily_data.fetch_tpex_day(date(2026, 12, 3))
    assert len(calls) == 2 and rows[0]["close"] == 602.0
    monkeypatch.setattr(daily_data.net, "get_json", lambda url, **k: tpex_payload("20261204", "578.00"))
    try:
        daily_data.fetch_tpex_day(date(2026, 12, 3))
        raise AssertionError("should reject wrong dates")
    except daily_data.net.FetchError as exc:
        assert "回傳 2026-12-04" in str(exc)


def test_twse_wrong_date(monkeypatch):
    from datetime import date
    payload = {"stat": "OK", "date": "20261204", "tables": []}
    monkeypatch.setattr(daily_data.net, "get_json", lambda url, **k: payload)
    try:
        daily_data.fetch_twse_day(date(2026, 12, 3))
        raise AssertionError("should reject")
    except daily_data.WrongDate:
        pass


def test_ai_normalise_rules():
    b_only = [{"level": "B", "source": "中央社", "date": "", "title": "x"}]
    r = ai.normalise({"risk": "high", "negative_a": True, "summary": "利空"}, b_only)
    assert r["verdict"] == "pass" and r["risk"] == "mid"
    with_a = b_only + [{"level": "A", "source": "公開資訊觀測站", "date": "", "title": "y"}]
    r = ai.normalise({"risk": "high", "negative_a": True, "summary": "虧損"}, with_a)
    assert r["verdict"] == "block" and r["source_level"] == "A"
    try:
        ai.normalise({"risk": "??"}, b_only)
        raise AssertionError("should fail")
    except ai.AIError:
        pass
