import asyncio
from types import SimpleNamespace

import main
from conftest import make_engine
from test_flow import prepare


class FakeBot:
    def __init__(self):
        self.log = []
        self.next_id = 100

    async def send_message(self, chat_id, text, reply_markup=None, disable_notification=False):
        self.next_id += 1
        self.log.append(("send", self.next_id, text, reply_markup))
        return SimpleNamespace(message_id=self.next_id)

    async def delete_message(self, chat_id, message_id):
        self.log.append(("delete", message_id))


def bot_data(eng, cfg):
    return {"cfg": cfg, "engine": eng, "chat": 1, "job_errors": set(), "panel_lock": asyncio.Lock(), "panel_id": None}


def run(coro):
    return asyncio.run(coro)


def sends(bot):
    return [e for e in bot.log if e[0] == "send"]


def test_panel_always_last(cfg, dbpath, clock, fake_market):
    eng = make_engine(cfg, dbpath, fake_market)
    bot, data = FakeBot(), bot_data(eng, cfg)
    run(main.refresh_panel(bot, data))
    first_panel = data["panel_id"]
    run(main.say(bot, data, "hello"))
    assert ("delete", first_panel) in bot.log
    last = sends(bot)[-1]
    assert "控制面板" in last[2] and last[3] is not None and data["panel_id"] == last[1]
    assert sends(bot)[-2][2] == "hello"


def test_buttons_and_code_query(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    fake_market.set("2330", 119.5, 119.0, 119.5)
    bot, data = FakeBot(), bot_data(eng, cfg)
    for action in ("mine", "list", "sim", "status", "query", "pause", "add"):
        run(main.run_action(action, bot, data))
    texts = [s[2] for s in sends(bot) if "控制面板" not in s[2]]
    assert "沒有加入監控" in texts[0]
    assert "今日觀察名單" in texts[1] and "台積電(2330)" in texts[1]
    assert "模擬交易詳報" in texts[2] and "趨勢版" in texts[2] and "不看大盤" in texts[2]
    assert "模擬本金 50,000" in texts[3]
    assert "股票代號" in texts[4]
    assert "代號 股數 成本" in texts[6]
    panel = str(sends(bot)[-1][3].to_dict())
    assert eng.paused and "恢復買進" in panel and "ui:sim" in panel and "ui:add" in panel and "ui:mine" in panel
    run(main.query("2330", bot, data))
    q = [s[2] for s in sends(bot) if s[2].startswith("🔎")][-1]
    assert "整股 119.5" in q and "零股 119.5" in q and "20MA" in q
    assert main.CODE_RE.match("2330") and main.CODE_RE.match("00400A") and not main.CODE_RE.match("hi")


class FakeQuery:
    def __init__(self, data):
        self.data = data

    async def answer(self):
        pass

    async def edit_message_reply_markup(self, reply_markup=None):
        pass


def fake_update(text=None, data=None):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=1),
                           effective_message=SimpleNamespace(text=text),
                           callback_query=FakeQuery(data) if data else None)


def test_add_and_remove_by_text_and_button(cfg, dbpath, clock, fake_market):
    prepare(cfg, dbpath, clock)
    eng = make_engine(cfg, dbpath, fake_market)
    bot, data = FakeBot(), bot_data(eng, cfg)
    ctx = SimpleNamespace(bot=bot, bot_data=data, args=[])
    run(main.on_text(fake_update("2330 10 119"), ctx))
    assert "已加入監控" in sends(bot)[-2][2]
    run(main.run_action("mine", bot, data))
    msg = sends(bot)[-2]
    assert "我的持股" in msg[2]
    rm = msg[3].inline_keyboard[0][0].callback_data
    assert rm.startswith("rm:")
    run(main.on_button(fake_update(data=rm), ctx))
    assert "已停止監控" in sends(bot)[-2][2]
    run(main.on_text(fake_update("2330"), ctx))
    assert sends(bot)[-2][2].startswith("🔎")
