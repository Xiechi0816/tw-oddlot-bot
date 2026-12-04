import news


def test_clean_and_time():
    assert news._clean("代子公司公告\r\n「公開發行」\r\n第二") == "代子公司公告 「公開發行」 第二"
    assert news._hhmm("90620") == "09:06"
    assert news._hhmm("105818") == "10:58"
    assert news._hhmm(None) == ""


def test_query():
    assert news.query_for("台積電", 3) == "台積電 when:3d"


def test_selfcheck_shapes_parse(monkeypatch):
    twse = [{"出表日期": "1151204", "發言日期": "1151203", "發言時間": "90620", "公司代號": "4977",
             "公司名稱": "眾達-KY", "主旨 ": "代子公司公告\r\n新增資金貸與", "符合條款": "第23款"}]
    tpex = [{"Date": "1151204", "發言日期": "1151203", "發言時間": "70004", "SecuritiesCompanyCode": "3489",
             "CompanyName": "長耀地產", "主旨": "公告更名"}]
    exdiv_twse = [{"Date": "1151208", "Code": "00400A", "Exdividend": "息", "CashDividend": "0.060000"}]
    exdiv_tpex = [{"ExRrightsExDividendDate": "1151126", "SecuritiesCompanyCode": "6523", "CashDividend": "4.00000000"}]
    data = {"t187ap04_L": twse, "mopsfin_t187ap04_O": tpex, "TWT48U_ALL": exdiv_twse, "tpex_exright_prepost": exdiv_tpex}
    monkeypatch.setattr(news.net, "get_json", lambda url, **k: data[url.rsplit("/", 1)[-1]])
    items, warnings = news.major_announcements(lookback_days=4000)
    assert [i["symbol"] for i in items] == ["4977", "3489"] and not warnings
    assert items[0]["title"] == "代子公司公告 新增資金貸與" and items[0]["time"] == "09:06"
    events, _ = news.exdiv_events()
    assert events == [{"symbol": "00400A", "date": "2026-12-08", "cash": 0.06},
                      {"symbol": "6523", "date": "2026-11-26", "cash": 4.0}]
