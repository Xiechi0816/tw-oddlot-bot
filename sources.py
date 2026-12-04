TWSE_DAILY = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=ALLBUT0999&response=json"
TPEX_DAILY = [
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={ad}&type=EW&response=json",
    "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&d={roc}&se=EW&o=json",
]
TWSE_HOLIDAYS = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"
EXCLUSIONS = [
    ("TWSE 處置股", "https://openapi.twse.com.tw/v1/announcement/punish"),
    ("TPEx 處置股", "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"),
]
MAJOR_NEWS = [
    ("TWSE", "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"),
    ("TPEx", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"),
]
EXDIV = [
    ("TWSE", "https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL"),
    ("TPEx", "https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost"),
]
GOOGLE_NEWS = "https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
MIS_QUOTE = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={channels}&json=1&delay=0"
MIS_ODD = "https://mis.twse.com.tw/stock/api/getOddInfo.jsp?ex_ch={channels}&json=1&delay=0"
FUGLE_QUOTE = "https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/{symbol}"
GEMINI ="https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

CODE_KEYS = ["Code", "SecuritiesCompanyCode", "CompanyCode", "證券代號", "公司代號", "股票代號", "代號", "SecuritiesCode", "StockNo"]
NAME_KEYS = ["Name", "CompanyName", "證券名稱", "公司名稱", "股票名稱", "名稱", "CompanyAbbreviation"]


def find_key(record, candidates):
    for key in candidates:
        if key in record and record[key] not in (None, ""):
            return record[key]
    for key, value in record.items():
        for cand in candidates:
            if cand in key and value not in (None, ""):
                return value
    return None
