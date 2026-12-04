import asyncio
import logging
import re
import threading
from logging.handlers import RotatingFileHandler

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import config
import db
import engine as engine_mod
import market
import notifier
import tradecal

log = logging.getLogger("bot")
_lock = threading.Lock()
CODE_RE = re.compile(r"^\d{4,6}[A-Za-z]?$")


def setup_logging():
    (config.BASE_DIR / "logs").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(config.BASE_DIR / "logs" / "bot.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def locked(fn, *args):
    with _lock:
        return fn(*args)


async def call(fn, *args):
    return await asyncio.to_thread(locked, fn, *args)


def panel_markup(eng):
    pause = ("▶️ 恢復買進", "ui:resume") if eng.paused else ("⏸ 暫停買進", "ui:pause")
    rows = [
        [("🤖 模擬詳報", "ui:sim"), ("📋 今日名單", "ui:list")],
        [("📊 我的持股", "ui:mine"), ("➕ 加入持股", "ui:add")],
        [("🔎 查股票", "ui:query"), ("📰 日報", "ui:report")],
        [pause, ("⚙️ 狀態", "ui:status")],
    ]
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


def panel_text(eng):
    buys = "暫停" if eng.paused else "運作中"
    return f"🎛 控制面板｜模擬自動交易{buys}\n傳「2330」查股票；傳「2330 10 2260」加入持股"


async def refresh_panel(bot, bot_data):
    async with bot_data["panel_lock"]:
        old = bot_data.get("panel_id")
        if old:
            try:
                await bot.delete_message(chat_id=bot_data["chat"], message_id=old)
            except TelegramError:
                pass
        try:
            msg = await bot.send_message(chat_id=bot_data["chat"], text=panel_text(bot_data["engine"]),
                                         reply_markup=panel_markup(bot_data["engine"]), disable_notification=True)
            bot_data["panel_id"] = msg.message_id
        except TelegramError as exc:
            log.error("panel send failed: %s", exc)


async def deliver(bot, bot_data, outs):
    if not outs:
        return
    await notifier.send_all(bot, bot_data["chat"], outs)
    await refresh_panel(bot, bot_data)


async def say(bot, bot_data, text):
    await deliver(bot, bot_data, [engine_mod.Out(text, "green")])


def make_job(fn, trading_only=True, session_only=False):
    async def job(ctx: ContextTypes.DEFAULT_TYPE):
        cfg = ctx.bot_data["cfg"]
        today = config.today()
        if trading_only and not tradecal.is_trading_day(today):
            return
        if session_only and not config.in_session(cfg):
            return
        try:
            outs = await call(fn)
        except Exception as exc:
            log.exception("job %s failed", fn.__name__)
            key = f"{fn.__name__}:{today}"
            outs = []
            if key not in ctx.bot_data["job_errors"]:
                ctx.bot_data["job_errors"].add(key)
                outs = [engine_mod.Out(f"⚠️ 系統：排程 {fn.__name__} 執行失敗：{exc}", "red")]
        await deliver(ctx.bot, ctx.bot_data, outs)
    job.__name__ = f"job_{fn.__name__}"
    return job


def authorised(update: Update, ctx):
    return update.effective_chat and update.effective_chat.id == ctx.bot_data["chat"]


def status_text(eng, cfg):
    providers = "、".join(p.name for p in eng.market.providers)
    return (f"⚙️ 模擬本金 {cfg['capital']['total']:,} 自動交易｜行情來源：{providers}\n"
            f"模擬自動買進：{'暫停' if eng.paused else '啟用'}｜AI：{'啟用' if cfg['ai']['enabled'] else '停用'}\n"
            f"今天{'是' if tradecal.is_trading_day(config.today()) else '不是'}交易日｜盤中：{'是' if config.in_session(cfg) else '否'}")


async def run_action(action, bot, bot_data):
    eng, cfg = bot_data["engine"], bot_data["cfg"]
    if action == "sim":
        await say(bot, bot_data, await call(eng.sim_report))
    elif action == "mine":
        text, rows = await call(eng.my_holdings)
        await deliver(bot, bot_data, [engine_mod.Out(text, "green", rows)])
    elif action == "add":
        await say(bot, bot_data, "請輸入：代號 股數 成本\n成本照元大 App 庫存的「均價」或「持有成本」填都可以\n例如 0050 233 94.52 或 0050 233 22024")
    elif action == "list":
        await say(bot, bot_data, await call(eng.watchlist_text))
    elif action == "report":
        await deliver(bot, bot_data, await call(eng.daily_report))
    elif action == "pause":
        eng.paused = True
        await say(bot, bot_data, "已暫停模擬自動買進，停損與賣出照常")
    elif action == "resume":
        eng.paused = False
        await say(bot, bot_data, "已恢復模擬自動買進")
    elif action == "status":
        await say(bot, bot_data, status_text(eng, cfg))
    elif action == "query":
        await say(bot, bot_data, "請直接輸入股票代號，例如 2330 或 0050")


async def query(symbol, bot, bot_data):
    await say(bot, bot_data, await call(bot_data["engine"].query_text, symbol.strip().upper()))


async def cmd_start(update, ctx):
    if authorised(update, ctx):
        await refresh_panel(ctx.bot, ctx.bot_data)


async def cmd_action(update, ctx):
    if not authorised(update, ctx):
        return
    name = update.effective_message.text.split()[0].lstrip("/").split("@")[0]
    if name == "q":
        if ctx.args:
            await query(ctx.args[0], ctx.bot, ctx.bot_data)
        else:
            await run_action("query", ctx.bot, ctx.bot_data)
        return
    await run_action({"hold": "mine", "pause": "pause", "resume": "resume", "report": "report", "status": "status"}[name],
                     ctx.bot, ctx.bot_data)


async def cmd_fill(update, ctx):
    if not authorised(update, ctx):
        return
    try:
        sid = int(ctx.args[0])
        price = float(ctx.args[1])
        shares = int(ctx.args[2]) if len(ctx.args) > 2 else None
    except (IndexError, ValueError):
        await say(ctx.bot, ctx.bot_data, "用法：/fill 訊號編號 價格 [股數]，例如 /fill 12 1048 2")
        return
    await say(ctx.bot, ctx.bot_data, await call(ctx.bot_data["engine"].on_fill, sid, price, shares))


async def on_text(update, ctx):
    if not authorised(update, ctx):
        return
    text = (update.effective_message.text or "").strip()
    aliases = {"持股": "mine", "庫存": "mine", "名單": "list", "績效": "sim", "模擬": "sim", "日報": "report",
               "暫停": "pause", "恢復": "resume", "狀態": "status"}
    if engine_mod.Engine.ADD_RE.match(text):
        await say(ctx.bot, ctx.bot_data, await call(ctx.bot_data["engine"].add_holding, text))
    elif CODE_RE.match(text):
        await query(text, ctx.bot, ctx.bot_data)
    elif text.startswith("查") and CODE_RE.match(text[1:].strip()):
        await query(text[1:], ctx.bot, ctx.bot_data)
    elif text in aliases:
        await run_action(aliases[text], ctx.bot, ctx.bot_data)
    else:
        await refresh_panel(ctx.bot, ctx.bot_data)


async def on_button(update, ctx):
    q = update.callback_query
    await q.answer()
    if not authorised(update, ctx):
        return
    action, _, raw = (q.data or "").partition(":")
    if action == "ui":
        await run_action(raw, ctx.bot, ctx.bot_data)
        return
    try:
        sid = int(raw)
    except ValueError:
        return
    eng = ctx.bot_data["engine"]
    fn = {"bought": eng.on_bought, "skip": eng.on_skip, "sold": eng.on_sold, "rm": eng.remove_holding}.get(action)
    if fn is None:
        return
    result = await call(fn, sid)
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass
    await say(ctx.bot, ctx.bot_data, result)


async def post_init(app):
    await refresh_panel(app.bot, app.bot_data)


def build(cfg, secrets, eng):
    app = Application.builder().token(secrets.telegram_token).post_init(post_init).build()
    app.bot_data.update(cfg=cfg, engine=eng, chat=secrets.telegram_chat_id, job_errors=set(),
                        panel_lock=asyncio.Lock(), panel_id=None)
    app.add_handler(CommandHandler(["start", "help", "menu"], cmd_start))
    app.add_handler(CommandHandler(["hold", "q", "pause", "resume", "report", "status"], cmd_action))
    app.add_handler(CommandHandler("fill", cmd_fill))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    s, x = cfg["schedule"], cfg["exit"]
    jq = app.job_queue
    jq.run_daily(make_job(eng.premarket), time=config.parse_hhmm(s["premarket"]), name="premarket")
    jq.run_repeating(make_job(eng.tick, session_only=True), interval=s["poll_seconds"], first=10, name="tick",
                     job_kwargs={"max_instances": 1, "coalesce": True})
    jq.run_repeating(make_job(eng.news_poll), interval=s["news_poll_minutes"] * 60, first=120, name="news",
                     job_kwargs={"max_instances": 1, "coalesce": True})
    jq.run_daily(make_job(eng.final_reminder), time=config.parse_hhmm(x["final_reminder"]), name="final")
    jq.run_daily(make_job(eng.daily_report), time=config.parse_hhmm(s["daily_report"]), name="daily")
    jq.run_daily(make_job(eng.weekly_report), time=config.parse_hhmm(s["weekly_report"]), name="weekly")
    jq.run_daily(make_job(eng.after_close), time=config.parse_hhmm(s["screening"]), name="screening")
    jq.run_daily(make_job(eng.exdiv_notice), time=config.parse_hhmm(s["exdiv_notice"]), name="exdiv")
    return app


def main():
    setup_logging()
    cfg = config.load_settings()
    secrets = config.load_secrets()
    if not secrets.telegram_token or not secrets.telegram_chat_id:
        raise SystemExit("請在 .env 設定 TELEGRAM_BOT_TOKEN 與 TELEGRAM_CHAT_ID")
    db.init_db()
    tradecal.load_holidays()
    eng = engine_mod.Engine(cfg, secrets, market.MarketData(cfg, secrets))
    app = build(cfg, secrets, eng)
    log.info("bot started in %s mode", cfg["run"]["mode"])
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
