import ai
import daily_data
import db
from conftest import legacy, make_engine, seed


def prepare(cfg, dbpath, clock):
    seed(dbpath, clock)
    with db.connect(dbpath) as conn:
        picks = daily_data.screen(conn, cfg)
        assert [p["symbol"] for p in picks] == ["2330"]
        db.save_watchlist(conn, clock().date().isoformat(), picks)


def test_sim_day_two_ladders(cfg, dbpath, clock, fake_market):
    cfg = legacy(cfg)
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    fake_market.set("2330", 119.5, 119.0, 119.5)
    msgs = eng.tick()
    assert len(msgs) == 1 and "【模擬】買進訊號" in msgs[0].text and not msgs[0].buttons
    assert "ATR 停損" in msgs[0].text
    with db.connect(dbpath) as conn:
        a = db.get_open_holdings(conn, "sim", "A")[0]
        b = db.get_open_holdings(conn, "sim", "B")[0]
    assert (a["cost"], a["shares"], a["stop_price"]) == (119.5, 83, 114.5)
    assert (b["cost"], b["shares"], b["stop_price"]) == (119.5, 83, 112.0)
    assert eng.tick() == []

    def stops():
        with db.connect(dbpath) as conn:
            return [(h["ladder"], h["ladder_stage"], h["stop_price"]) for h in db.get_open_holdings(conn, "sim")]

    fake_market.set("2330", 124.5)
    clock.advance(1)
    msgs = eng.tick()
    assert len(msgs) == 1 and "【模擬・對照B】停損上移" in msgs[0].text and msgs[0].level == "green"
    assert sorted(stops()) == [("A", 0, 114.5), ("B", 1, 120.5)]

    fake_market.set("2330", 127.5)
    clock.advance(1)
    msgs = eng.tick()
    assert any("改用 20 日線移動停利" in m.text for m in msgs)
    assert sorted(stops()) == [("A", 2, 120.5), ("B", 1, 120.5)]

    fake_market.set("2330", 131.0)
    clock.advance(1)
    eng.tick()
    assert sorted(stops()) == [("A", 2, 120.5), ("B", 2, 124.0)]

    fake_market.set("2330", 123.0, 123.0, 123.5)
    clock.advance(1)
    eng.tick()
    with db.connect(dbpath) as conn:
        assert len(db.get_open_holdings(conn, "sim", "A")) == 1
        assert db.get_open_holdings(conn, "sim", "B") == []
        assert db.realized_pnl(conn, "sim", "B") > 0
    report = eng.daily_report()[0].text
    assert "A 趨勢版（主）" in report and "B 階梯版（對照）" in report and "我的持股" not in report.split("🤖")[0]
    detail = eng.sim_report()
    assert "虛擬本金 50,000" in detail and "台積電(2330) 83 股" in detail and "B 階梯版（對照）" in detail and "已平倉 1 筆" in detail


def test_live_stop_resend_and_buttons(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    assert "格式" in eng.add_holding("2330 abc")
    assert "找不到" in eng.add_holding("9998 10 50")
    assert "已加入監控" in eng.add_holding("2330 40 119")
    with db.connect(dbpath) as conn:
        h = db.get_open_holdings(conn, "live")[0]
    assert h["cost"] == 119.0 and h["shares"] == 40 and h["stop_price"] == 114.0
    fake_market.set("2330", 120.0)
    assert "已加碼" in eng.add_holding("2330 10")
    with db.connect(dbpath) as conn:
        h = db.get_open_holdings(conn, "live")[0]
    assert h["shares"] == 50 and h["cost"] == 119.2
    text, rows = eng.my_holdings()
    assert "台積電(2330) 50 股" in text and rows[0][0][1] == f"rm:{h['id']}"

    fake_market.set("2330", 111.0, 110.5, 111.0)
    clock.advance(1)
    first = eng.tick()
    stop = [m for m in first if "停損！" in m.text]
    assert len(stop) == 1 and "第 1/3 次" in stop[0].text and stop[0].buttons[0][0] == "已賣出"
    assert stop[0].level != "green" and "【模擬】" not in stop[0].text
    clock.advance(5)
    assert [m for m in eng.tick() if "停損！" in m.text] == []
    clock.advance(11)
    again = [m for m in eng.tick() if "停損！" in m.text]
    assert len(again) == 1 and "第 2/3 次" in again[0].text and again[0].signal_id == stop[0].signal_id
    for _ in range(3):
        clock.advance(16)
        eng.tick()
    final = eng.final_reminder()
    assert len(final) == 1 and "最後提醒" in final[0].text

    assert "已記錄賣出" in eng.on_sold(stop[0].signal_id)
    assert "已經平倉" in eng.on_sold(stop[0].signal_id)
    assert eng.final_reminder() == []
    with db.connect(dbpath) as conn:
        assert db.get_open_holdings(conn, "live") == []
        assert db.realized_pnl(conn, "live", "A") < -300
    assert "沒有加入監控" in eng.my_holdings()[0]


def test_remove_holding(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    eng.add_holding("2330 5 119")
    with db.connect(dbpath) as conn:
        hid = db.get_open_holdings(conn, "live")[0]["id"]
    assert "已停止監控" in eng.remove_holding(hid)
    assert "找不到" in eng.remove_holding(hid)
    fake_market.set("2330", 100.0)
    assert [m for m in eng.tick() if "停損" in m.text and "【模擬】" not in m.text] == []
    assert "勝率" in eng.sim_report()


def test_ai_failure_blocks_buy(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market, ai_result=ai.AIError("down"))
    fake_market.set("2330", 119.5)
    msgs = eng.tick()
    assert len(msgs) == 1 and "AI 新聞檢查失敗" in msgs[0].text
    with db.connect(dbpath) as conn:
        assert db.get_open_holdings(conn, "sim") == []
    assert eng.tick() == []


def test_ai_block(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    blocked = {"verdict": "block", "risk": "high", "summary": "財報延遲", "source_level": "A", "negative_a": True}
    eng = make_engine(cfg, dbpath, fake_market, ai_result=blocked)
    fake_market.set("2330", 119.5)
    assert eng.tick() == []
    with db.connect(dbpath) as conn:
        sig = db.signals_on(conn, clock().date().isoformat())[0]
    assert sig["ai_verdict"] == "block"


def test_entry_rejects_wide_spread_and_far_price(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    fake_market.set("2330", 119.5, 117.0, 119.5)
    assert eng.tick() == []
    fake_market.set("2330", 130.0)
    assert eng.tick() == []


def test_circuit_breaker(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    with db.connect(dbpath) as conn:
        for lad in ("A", "B"):
            hid = db.open_holding(conn, "sim", lad, "9999", "stock", 1, 100, 94)
            db.close_holding(conn, hid, 0, "STOP", -5200)
    fake_market.set("2330", 119.5)
    msgs = eng.tick()
    assert len(msgs) == 1 and "熔斷" in msgs[0].text
    assert eng.tick() == []


def test_premarket_and_holdings(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    msgs = eng.premarket()
    assert "盤前報告" in msgs[0].text and "台積電(2330)" in msgs[0].text
    fake_market.set("2330", 119.5)
    eng.tick()
    report = eng.sim_report()
    assert "台積電(2330)" in report and "總資產 49," in report


def test_market_filter_blocks_buys(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    end = clock().date()
    from datetime import timedelta
    with db.connect(dbpath) as conn:
        db.upsert_symbols(conn, [{"symbol": "0050", "name": "元大台灣50", "market": "TWSE", "kind": "etf"}])
        rows, d = [], end - timedelta(days=1)
        for i in range(70):
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            rows.append({"symbol": "0050", "date": d.isoformat(), "close": 100 + i})
            d -= timedelta(days=1)
        db.upsert_bars(conn, rows)
    eng = make_engine(cfg, dbpath, fake_market)
    fake_market.set("2330", 119.5)
    msgs = eng.tick()
    assert len(msgs) == 2 and "大盤偏弱" in msgs[0].text and "主帳戶今日不買" in msgs[0].text
    assert "B 趨勢版（不看大盤）" in msgs[1].text and "A 趨勢版" not in msgs[1].text
    assert eng.tick() == []
    with db.connect(dbpath) as conn:
        assert db.get_open_holdings(conn, "sim", "A") == []
        assert len(db.get_open_holdings(conn, "sim", "B")) == 1
    detail = eng.sim_report()
    assert "B 趨勢版（不看大盤）（對照）" in detail


def test_total_amount_cost_and_fix(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    fake_market.set("2330", 120.0)
    msg = eng.add_holding("2330 10 1190")
    assert "判斷為總金額" in msg and "@ 119.0" in msg
    assert "總金額" not in eng.add_holding("2330 1 121")
    import set_live_cost
    set_live_cost.main(["2330", "1300"], dbpath)
    with db.connect(dbpath) as conn:
        h = db.get_open_holdings(conn, "live")[0]
    assert h["shares"] == 11 and abs(h["cost"] * h["shares"] - 1300) < 0.01 and h["stop_price"] < h["cost"]
