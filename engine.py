import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import ai
import config
import daily_data
import db
import indicators as ind
import news
import strategy
import tradecal

log = logging.getLogger(__name__)

SELL_TYPES = ("STOP", "SELL_SUGGEST", "TIME_EXIT")


@dataclass
class Out:
    text: str
    level: str = "yellow"
    buttons: list = field(default_factory=list)
    signal_id: int | None = None


class Engine:
    def __init__(self, cfg, secrets, market, db_path=db.DB_PATH,
                 news_fn=news.news_for, ann_fn=news.major_announcements,
                 ai_fn=ai.buy_check, exdiv_fn=news.exdiv_events):
        self.cfg = cfg
        self.secrets = secrets
        self.market = market
        self.db_path = db_path
        self.news_fn = news_fn
        self.ann_fn = ann_fn
        self.ai_fn = ai_fn
        self.exdiv_fn = exdiv_fn
        self.paused = False
        self.last_prices = {}
        self.day = None
        self.reset_day()

    mode = "sim"
    sim = True
    tag = "【模擬】"

    @property
    def ladders(self):
        return self.cfg["run"]["sim_ladders"]

    @property
    def primary(self):
        return self.cfg["run"]["notify_sim_ladder"]

    @property
    def live_ladder(self):
        return self.cfg["run"]["live_ladder"]

    @staticmethod
    def is_sim(h):
        return h["mode"] == "sim"

    def tag_of(self, h):
        if not self.is_sim(h):
            return ""
        return "【模擬】" if h["ladder"] == self.primary else f"【模擬・對照{h['ladder']}】"

    def level(self, h, level):
        return "green" if self.is_sim(h) else level

    def reset_day(self):
        today = config.today().isoformat()
        if self.day == today:
            return
        self.day = today
        self.ai_cache = {}
        self.daily_flags = {}
        self.metrics_cache = {}
        self.market_drop = False
        self.seen_ann = set()
        self.announcements = None
        self.alerts = set()

    def connect(self):
        return db.connect(self.db_path)

    def meta(self, conn, symbol):
        row = db.get_symbol(conn, symbol)
        if row is None:
            return {"name": symbol, "market": "TWSE", "kind": "stock"}
        return {"name": row["name"], "market": row["market"], "kind": row["kind"]}

    def label(self, conn, symbol):
        return f"{self.meta(conn, symbol)['name']}({symbol})"

    def metrics(self, conn, symbol):
        if symbol not in self.metrics_cache:
            bars = db.get_bars(conn, symbol, limit=self.cfg["entry"]["ma_long"] + 40)
            self.metrics_cache[symbol] = daily_data.metrics(bars, self.cfg)
        return self.metrics_cache[symbol]

    def alert_once(self, key, text):
        if key in self.alerts:
            return []
        self.alerts.add(key)
        return [Out(f"⚠️ 系統：{text}", "red")]

    def get_announcements(self):
        if self.announcements is None:
            items, warnings = self.ann_fn()
            self.announcements = items
            for w in warnings:
                log.warning(w)
        return self.announcements

    def ai_verdict(self, conn, symbol):
        if symbol in self.ai_cache:
            return self.ai_cache[symbol]
        if not self.cfg["ai"]["enabled"]:
            result = {"verdict": "pass", "risk": "-", "summary": "AI 過濾已停用", "source_level": "-", "negative_a": False}
        else:
            try:
                items = self.news_fn(symbol, self.meta(conn, symbol)["name"], self.cfg, self.get_announcements())
                result = self.ai_fn(symbol, self.meta(conn, symbol)["name"], items, self.cfg, self.secrets.gemini_key)
            except (news.NewsError, ai.AIError) as exc:
                log.warning("AI check failed for %s: %s", symbol, exc)
                result = None
        self.ai_cache[symbol] = result
        return result

    def open_holdings(self, conn, ladder=None, mode="sim"):
        return db.get_open_holdings(conn, mode, ladder)

    def market_state(self, conn):
        if "market_state" not in self.metrics_cache:
            bars = db.get_bars(conn, self.cfg["market_filter"]["symbol"], limit=self.cfg["market_filter"]["ma"] + 5)
            self.metrics_cache["market_state"] = strategy.market_ok(bars, self.cfg)
        return self.metrics_cache["market_state"]

    def capacity(self, conn, ladder):
        holds = self.open_holdings(conn, ladder)
        realized = db.realized_pnl(conn, self.mode, ladder)
        eq = strategy.equity(holds, self.last_prices, realized, self.cfg)
        return {
            "holds": holds,
            "positions": len(holds),
            "cash": eq["cash"],
            "total_pnl": eq["total_pnl"],
            "breaker": eq["total_pnl"] <= self.cfg["capital"]["circuit_breaker"],
        }

    def premarket(self):
        self.reset_day()
        msgs = []
        with self.connect() as conn:
            watch = db.get_watchlist(conn, self.day)
            holds = self.open_holdings(conn, mode=None)
            anns = self.get_announcements()
            for a in anns:
                self.seen_ann.add((a["symbol"], a["title"]))
            msgs += self.apply_exdiv(conn, holds)
            holds = self.open_holdings(conn, mode=None)
            hold_syms = sorted({h["symbol"] for h in holds})
            lines = [f"🌅 盤前報告 {self.day}", ""]
            if not watch:
                lines.append("今日沒有觀察名單（可能是資料不足或無符合條件的標的）")
            else:
                lines.append("觀察名單：")
            for r in watch:
                res = self.ai_verdict(conn, r["symbol"])
                if res is None:
                    note, risk = "AI 檢查失敗，今日暫不發買進訊號", "error"
                else:
                    note, risk = res["summary"], res["risk"]
                if res is not None and res["verdict"] == "block":
                    conn.execute("UPDATE watchlist SET ai_risk = 'high', ai_note = ? WHERE date = ? AND symbol = ?",
                                 (note, self.day, r["symbol"]))
                    status = "⛔ 排除"
                else:
                    conn.execute("UPDATE watchlist SET ai_risk = ?, ai_note = ? WHERE date = ? AND symbol = ?",
                                 (risk, note, self.day, r["symbol"]))
                    status = "✅" if res is not None else "⚠️"
                kind = "ETF" if r["kind"] == "etf" else "個股"
                lines.append(f"{r['rank']}. {status} {self.label(conn, r['symbol'])} {kind} 分數 {r['score']:.2f}｜{note}")
            if hold_syms:
                lines += ["", "持股停損價："]
            for h in holds:
                m = self.metrics(conn, h["symbol"])
                flags = strategy.daily_flags_for(m, self.cfg)
                res = self.ai_verdict(conn, h["symbol"])
                if res is not None and res["negative_a"]:
                    flags.append(f"A 級利空：{res['summary']}")
                self.daily_flags[h["symbol"]] = flags
                if not self.notify_this(h):
                    continue
                own = [a["title"] for a in anns if a["symbol"] == h["symbol"]]
                extra = f"｜公告：{own[0]}" if own else ""
                flag_text = f"｜注意：{'、'.join(flags)}" if flags else ""
                lines.append(f"• {self.tag_of(h)}{self.label(conn, h['symbol'])} {h['shares']} 股 成本 {h['cost']} 停損 {h['stop_price']}{flag_text}{extra}")
            msgs.append(Out("\n".join(lines), "yellow"))
        return msgs

    def apply_exdiv(self, conn, holds):
        if not holds:
            return []
        events, warnings = self.exdiv_fn()
        msgs = []
        for w in warnings:
            log.warning(w)
        todays = {e["symbol"]: e for e in events if e["date"] == self.day}
        for h in holds:
            e = todays.get(h["symbol"])
            if not e or not db.should_notify(conn, h["symbol"], f"EXDIV:{h['id']}"):
                continue
            db.mark_notified(conn, h["symbol"], f"EXDIV:{h['id']}")
            if e["cash"]:
                new_stop = ind.round_tick(max(h["stop_price"] - e["cash"], 0.01), h["kind"], "down")
                db.update_holding(conn, h["id"], stop_price=new_stop,
                                  high_since_entry=max(h["high_since_entry"] - e["cash"], h["cost"]))
                text = f"今日除息 {e['cash']} 元，停損價已由 {h['stop_price']} 下調至 {new_stop}"
            else:
                text = "今日除權息，但抓不到配息金額，停損價未調整，請留意開盤跳空"
            sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type="EX_DIV",
                                   stop_price=h["stop_price"], reason=text, holding_id=h["id"])
            if self.notify_this(h):
                msgs.append(Out(f"🟡 {self.tag_of(h)}{self.label(conn, h['symbol'])} {text}", self.level(h, "yellow"), signal_id=sid))
        return msgs

    def tick(self):
        self.reset_day()
        msgs = []
        with self.connect() as conn:
            watch = [r for r in db.get_watchlist(conn, self.day) if r["ai_risk"] not in ("high", "error")]
            holds = self.open_holdings(conn, mode=None)
            wanted = []
            for sym in [h["symbol"] for h in holds] + [r["symbol"] for r in watch]:
                if sym not in [w[0] for w in wanted]:
                    wanted.append((sym, self.meta(conn, sym)["market"]))
            if not wanted:
                return msgs
            quotes, errors = self.market.quotes(wanted)
            for e in errors[:3]:
                log.warning(e)
            if self.market.unhealthy:
                msgs += self.alert_once("market", "零股行情連續取得失敗，停損監控與買進訊號暫停，請自行留意持股")
            for sym, q in quotes.items():
                if q.last:
                    self.last_prices[sym] = q.last
            change = self.market.index_change()
            if change is not None and change <= self.cfg["market"]["market_drop_pct"] and not self.market_drop:
                self.market_drop = True
                msgs.append(Out(f"🟡 大盤急跌：加權指數 {change:.2%}，持股請留意", "yellow"))
            for h in holds:
                try:
                    msgs += self.manage_holding(conn, h, quotes.get(h["symbol"]))
                except Exception:
                    log.exception("manage holding %s failed", h["id"])
            if not self.paused and not self.market.unhealthy:
                msgs += self.entries(conn, watch, quotes)
        return msgs

    def pnl(self, h, price):
        return ind.net_pnl(h["cost"], price, h["shares"], h["kind"], self.cfg["fees"], h["mode"] == "live")

    def notify_this(self, h):
        return True

    def manage_holding(self, conn, h, q):
        price = q.last if q else None
        if price is None:
            return []
        msgs = []
        db.update_extremes(conn, h["id"], price)
        high = max(h["high_since_entry"], price)
        m = self.metrics(conn, h["symbol"])
        stage, stop = strategy.update_stop(h["cost"], high, h["kind"], h["ladder_stage"], h["stop_price"], self.cfg,
                                           h["ladder"], m["ma_mid"] if m else None)
        if stage != h["ladder_stage"] or stop != h["stop_price"]:
            db.set_stop(conn, h["id"], stop, stage)
        label = self.label(conn, h["symbol"])
        if stage > h["ladder_stage"]:
            sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type="LOCK_UP", price=price,
                                   stop_price=stop, reason=f"第 {stage} 階", holding_id=h["id"])
            if self.notify_this(h):
                gain = high / h["cost"] - 1
                if strategy.is_trend(self.cfg, h["ladder"]):
                    what = "已保本" if stage == 1 else "改用 20 日線移動停利"
                else:
                    what = f"進入第 {stage} 階"
                msgs.append(Out(f"🟡 {self.tag_of(h)}停損上移 {label}\n最高漲幅 {gain:.2%}，{what}\n停損價上移至 {stop}（成本 {h['cost']}）", self.level(h, "yellow"), signal_id=sid))
        action = strategy.exit_check(price, stop, self.cfg)
        if action == "STOP":
            return msgs + self.stop_out(conn, h, q, price, stop, label)
        if action == "STOP_WARN":
            cond = f"WARN:{h['id']}"
            if db.should_notify(conn, h["symbol"], cond):
                db.mark_notified(conn, h["symbol"], cond)
                sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type="STOP_WARN", price=price,
                                       stop_price=stop, holding_id=h["id"])
                if self.notify_this(h):
                    msgs.append(Out(f"🟡 {self.tag_of(h)}停損預警 {label}\n現價 {price}，距停損價 {stop} 不到 {self.cfg['exit']['warn_pct']:.0%}", self.level(h, "yellow"), signal_id=sid))
        held = len(tradecal.trading_days_between(date.fromisoformat(h["entry_date"]), config.today())) - 1
        if held >= strategy.time_exit_days(self.cfg, h["ladder"]) and stage < strategy.trail_stage(self.cfg, h["ladder"], h["kind"]):
            msgs += self.sell_event(conn, h, q, price, "TIME_EXIT", f"持有 {held} 個交易日未達停利", label, execute_in_sim=True)
            return msgs
        if stage >= 1:
            flags = strategy.sell_flags(price, m, self.daily_flags.get(h["symbol"], []), self.market_drop)
            if len(flags) >= self.cfg["exit"]["suggest_min_flags"]:
                msgs += self.sell_event(conn, h, q, price, "SELL_SUGGEST", "、".join(flags), label, execute_in_sim=False)
        return msgs

    def sell_event(self, conn, h, q, price, kind, reason, label, execute_in_sim):
        cond = f"{kind}:{h['id']}"
        if not db.should_notify(conn, h["symbol"], cond):
            return []
        db.mark_notified(conn, h["symbol"], cond)
        exit_px = (q.bid if q and q.bid else price)
        sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type=kind, price=price,
                               suggested_price=exit_px, shares=h["shares"], stop_price=h["stop_price"],
                               reason=reason, holding_id=h["id"])
        title = "時間出場" if kind == "TIME_EXIT" else "建議賣出"
        pnl = self.pnl(h, exit_px)
        if self.is_sim(h):
            if execute_in_sim:
                db.close_holding(conn, h["id"], exit_px, kind, pnl)
            if not self.notify_this(h):
                return []
            done = "已模擬賣出" if execute_in_sim else "僅記錄，模擬不執行"
            return [Out(f"🟡 {self.tag}{title} {label}\n理由：{reason}\n賣出價 {exit_px}，損益 {pnl:+.0f} 元（{done}）", "green", signal_id=sid)]
        text = f"🟡 {title} {label}\n理由：{reason}\n建議賣出 {h['shares']} 股，限價 {exit_px}\n預估損益 {pnl:+.0f} 元"
        return [Out(text, "yellow", [("已賣出", f"sold:{sid}"), ("先不賣", f"skip:{sid}")], sid)]

    def stop_out(self, conn, h, q, price, stop, label):
        cond = f"STOP:{h['id']}"
        exit_px = q.bid if q and q.bid else price
        pnl = self.pnl(h, exit_px)
        if self.is_sim(h):
            db.close_holding(conn, h["id"], exit_px, "STOP", pnl)
            sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type="STOP", price=price,
                                   suggested_price=exit_px, shares=h["shares"], stop_price=stop, holding_id=h["id"])
            if not self.notify_this(h):
                return []
            return [Out(f"🔴 {self.tag}停損出場 {label}\n觸發價 {price}（停損價 {stop}），模擬賣出 {exit_px}\n損益 {pnl:+.0f} 元", "green", signal_id=sid)]
        x = self.cfg["exit"]
        if not db.should_notify(conn, h["symbol"], cond, x["stop_resend_minutes"], x["stop_max_sends"]):
            return []
        state = db.get_notify(conn, h["symbol"], cond)
        if state is None:
            sid = db.record_signal(conn, mode=h["mode"], symbol=h["symbol"], type="STOP", price=price,
                                   suggested_price=exit_px, shares=h["shares"], stop_price=stop, holding_id=h["id"])
        else:
            sid = db.last_signal_for(conn, h["id"], "STOP")["id"]
        db.mark_notified(conn, h["symbol"], cond)
        count = db.get_notify(conn, h["symbol"], cond)["send_count"]
        text = (f"🔴 停損！請立即賣出 {label}\n{h['shares']} 股，建議限價 {exit_px}（零股委買價）\n"
                f"現價 {price}，停損價 {stop}，預估損益 {pnl:+.0f} 元\n第 {count}/{x['stop_max_sends']} 次提醒")
        return [Out(text, "red", [("已賣出", f"sold:{sid}")], sid)]

    def entries(self, conn, watch, quotes):
        msgs = []
        caps = {lad: self.capacity(conn, lad) for lad in self.ladders}
        if caps[self.primary]["breaker"]:
            msgs += self.alert_once("breaker", f"主帳戶總損益 {caps[self.primary]['total_pnl']:+.0f} 元已達熔斷線 {self.cfg['capital']['circuit_breaker']}，主帳戶停止買進")
        ok_market, detail = self.market_state(conn)
        if not ok_market:
            close, ma = detail
            msgs += self.alert_once("marketfilter", f"大盤偏弱：{self.cfg['market_filter']['symbol']} 收盤 {close} 低於 {self.cfg['market_filter']['ma']} 日線 {ma:.2f}，主帳戶今日不買（對照組照常交易，停損照常監控）")
        active = [lad for lad in self.ladders
                  if not caps[lad]["breaker"] and (ok_market or not strategy.uses_market_filter(self.cfg, lad))]
        if not active:
            return msgs
        maxpos = self.cfg["capital"]["max_positions"]
        for r in watch:
            sym = r["symbol"]
            targets = [lad for lad in active
                       if caps[lad]["positions"] < maxpos and sym not in {h["symbol"] for h in caps[lad]["holds"]}]
            if not targets or not db.should_notify(conn, sym, "BUY"):
                continue
            q = quotes.get(sym)
            m = self.metrics(conn, sym)
            if q is None or m is None:
                continue
            ok, reason, limit = strategy.entry_check(q, m, r["kind"], self.cfg)
            if not ok:
                continue
            budget = min(self.cfg["capital"]["per_position"], max(caps[lad]["cash"] for lad in targets))
            shares = strategy.position_shares(limit, budget, self.cfg)
            if shares < 1:
                continue
            res = self.ai_verdict(conn, sym)
            db.mark_notified(conn, sym, "BUY")
            stops = {lad: strategy.initial_stop(limit, r["kind"], self.cfg, lad, m["atr"]) for lad in self.ladders}
            lead = self.primary if self.primary in targets else targets[0]
            stop = stops[lead]
            base = dict(mode=self.mode, symbol=sym, type="BUY", price=q.last, suggested_price=limit,
                        shares=shares, stop_price=stop, reason=reason)
            if res is None:
                db.record_signal(conn, **base, ai_verdict="block", ai_summary="AI 檢查失敗")
                msgs += self.alert_once("ai", "AI 新聞檢查失敗，相關買進訊號已擋下（停損通知不受影響）")
                continue
            sid = db.record_signal(conn, **base, ai_verdict=res["verdict"], ai_risk=res["risk"],
                                   ai_summary=res["summary"], ai_source_level=res["source_level"])
            if res["verdict"] == "block":
                continue
            bought = []
            for lad in targets:
                cap = caps[lad]
                if cap["cash"] >= limit * shares:
                    hid = db.open_holding(conn, "sim", lad, sym, r["kind"], shares, limit, stops[lad], sid)
                    cap["positions"] += 1
                    cap["cash"] -= limit * shares
                    cap["holds"] = list(cap["holds"]) + [{"symbol": sym, "id": hid}]
                    bought.append(lad)
            if bought:
                msgs.append(self.buy_message(conn, sym, r["kind"], q, limit, shares, stops[bought[0]], reason, res, sid, bought))
        return msgs

    def buy_message(self, conn, sym, kind, q, limit, shares, stop, reason, res, sid, bought=None):
        bought = bought or [self.primary]
        ladder_text = strategy.stop_text(self.cfg, bought[0], kind)
        spread = f"{q.spread_pct:.2%}" if q.spread_pct is not None else "-"
        text = (f"🟡 {self.tag}買進訊號 {self.label(conn, sym)}\n"
                f"現價 {q.last}｜委買 {q.bid} / 委賣 {q.ask}（價差 {spread}）\n"
                f"建議限價 {limit} 買 {shares} 股，約 {limit * shares:,.0f} 元\n"
                f"停損價 {stop}（-{1 - stop / limit:.2%}）｜{ladder_text}\n"
                f"理由：{reason}\n"
                f"消息面（{res['source_level']} 級，風險 {res['risk']}）：{res['summary']}")
        who = "、".join(f"{lad} {strategy.ladder_name(self.cfg, lad)}" for lad in bought)
        return Out(text + f"\n（已模擬買進：{who}）", "green", signal_id=sid)

    def news_poll(self):
        self.reset_day()
        msgs = []
        items, warnings = self.ann_fn()
        self.announcements = items
        with self.connect() as conn:
            hold_syms = {h["symbol"] for h in self.open_holdings(conn, mode=None) if self.notify_this(h)}
            live_syms = {h["symbol"] for h in self.open_holdings(conn, mode="live")}
            watch_syms = {r["symbol"] for r in db.get_watchlist(conn, self.day)}
            for a in items:
                key = (a["symbol"], a["title"])
                if key in self.seen_ann:
                    continue
                self.seen_ann.add(key)
                if a["symbol"] in watch_syms or a["symbol"] in hold_syms:
                    self.ai_cache.pop(a["symbol"], None)
                if a["symbol"] in hold_syms:
                    sid = db.record_signal(conn, mode="live" if a["symbol"] in live_syms else "sim", symbol=a["symbol"], type="NEWS", reason=a["title"],
                                           ai_source_level="A")
                    msgs.append(Out(f"🔴 持股重大訊息 {self.label(conn, a['symbol'])}\n{a['title']}\n（公開資訊觀測站 {a['date']} {a['time']}）", "red", signal_id=sid))
        return msgs

    def final_reminder(self):
        msgs = []
        with self.connect() as conn:
            for h in self.open_holdings(conn, mode="live"):
                state = db.get_notify(conn, h["symbol"], f"STOP:{h['id']}")
                if state is None or state["resolved"]:
                    continue
                sig = db.last_signal_for(conn, h["id"], "STOP")
                msgs.append(Out(f"⏰ 收盤前最後提醒：{self.label(conn, h['symbol'])} 已跌破停損價 {h['stop_price']}，零股 13:30 收盤，請盡快處理", "red",
                                [("已賣出", f"sold:{sig['id']}")], sig["id"]))
        return msgs

    def daily_report(self):
        self.reset_day()
        with self.connect() as conn:
            lines = [f"📊 日報 {self.day}", "", "🤖 模擬交易"]
            for lad in self.ladders:
                pf = self.portfolio(conn, lad)
                db.save_snapshot(conn, self.day, "sim", lad, pf["realized"], pf["unrealized"], len(pf["holds"]))
                name = strategy.ladder_name(self.cfg, lad) + ("（主）" if lad == self.primary else "（對照）")
                lines.append(f"{lad} {name}：總資產 {pf['total']:,.0f}（{pf['ret']:+.2%}）｜持股 {len(pf['holds'])} 檔")
            sigs = db.signals_on(conn, self.day, "sim")
            buys = sum(1 for x in sigs if x["type"] == "BUY" and x["ai_verdict"] == "pass")
            blocked = sum(1 for x in sigs if x["type"] == "BUY" and x["ai_verdict"] == "block")
            exits = sum(1 for x in sigs if x["type"] in ("STOP", "TIME_EXIT"))
            lines.append(f"今日買進 {buys}｜出場 {exits}｜AI 擋下 {blocked}")
        text, _ = self.my_holdings()
        lines += ["", text]
        return [Out("\n".join(lines), "yellow")]

    def weekly_report(self):
        today = config.today()
        if today.weekday() != self.cfg["schedule"]["weekly_weekday"]:
            return []
        start = (today - timedelta(days=today.weekday())).isoformat()
        with self.connect() as conn:
            lines = [f"📈 {self.tag}週報 {start} ~ {today.isoformat()}"]
            for lad in self.ladders:
                week = strategy.payoff_stats(db.closed_between(conn, start, today.isoformat(), self.mode, lad))
                all_time = strategy.payoff_stats(db.closed_between(conn, "0000-01-01", today.isoformat(), self.mode, lad))
                lines.append(f"\n{lad} {strategy.ladder_name(self.cfg, lad)}：本週 {week['trades']} 筆，損益 {week['pnl']:+.0f}")
                wr = f"{all_time['win_rate']:.0%}" if all_time["win_rate"] is not None else "-"
                po = f"{all_time['payoff']:.2f}" if all_time["payoff"] is not None else "-"
                lines.append(f"累計 {all_time['trades']} 筆｜勝率 {wr}｜賺賠比 {po}｜已實現 {all_time['pnl']:+.0f}")
            snaps = db.snapshots_between(conn, "0000-01-01", today.isoformat(), self.mode, self.primary)
            if snaps:
                first = snaps[0]["date"]
                bars = [b for b in db.get_bars(conn, "0050", limit=400) if b["date"] >= first]
                if len(bars) >= 2:
                    bench = bars[-1]["close"] / bars[0]["close"] - 1
                    mine = (snaps[-1]["realized_pnl"] + snaps[-1]["unrealized_pnl"]) / self.cfg["capital"]["total"]
                    lines.append(f"\n自 {first} 起：本策略 {mine:+.2%}｜0050 {bench:+.2%}")
        return [Out("\n".join(lines), "green")]

    def after_close(self):
        self.reset_day()
        with self.connect() as conn:
            target, picks, warnings = daily_data.run_after_close(conn, self.cfg)
            enough = len(db.get_bars(conn, "2330", limit=self.cfg["entry"]["ma_long"])) >= self.cfg["entry"]["ma_long"]
            lines = [f"🗂️ 明日（{target}）觀察名單 {len(picks)} 檔"]
            for p in picks:
                lines.append(f"{p['rank']}. {self.label(conn, p['symbol'])} {'ETF' if p['kind'] == 'etf' else '個股'} {p['score']:.2f}")
            msgs = [Out("\n".join(lines), "green")]
            if not enough:
                msgs += self.alert_once("history", "歷史日 K 不足 60 天，請先執行 python setup.py 回補資料")
            for w in warnings:
                msgs += self.alert_once(f"warn:{w}", w)
        return msgs

    def exdiv_notice(self):
        with self.connect() as conn:
            holds = [h for h in self.open_holdings(conn, mode=None) if self.notify_this(h)]
            if not holds:
                return []
            events, _ = self.exdiv_fn()
            nxt = tradecal.next_trading_day(config.today()).isoformat()
            msgs = []
            for h in holds:
                for e in events:
                    if e["symbol"] == h["symbol"] and e["date"] == nxt:
                        cash = f"現金股利 {e['cash']} 元，" if e["cash"] else ""
                        msgs.append(Out(f"🟡 {self.tag_of(h)}{self.label(conn, h['symbol'])} 明天（{nxt}）除權息，{cash}停損價將在開盤前自動下調", self.level(h, "yellow")))
        return msgs

    def on_bought(self, signal_id):
        with self.connect() as conn:
            sig = db.get_signal(conn, signal_id)
            if sig is None or sig["type"] != "BUY":
                return "找不到這筆買進訊號"
            if db.find_holding_by_signal(conn, signal_id):
                return "這筆已經記錄過了"
            kind = self.meta(conn, sig["symbol"])["kind"]
            db.open_holding(conn, "live", self.cfg["run"]["live_ladder"], sig["symbol"], kind,
                            sig["shares"], sig["suggested_price"], sig["stop_price"], signal_id)
            db.set_user_action(conn, signal_id, "bought", sig["suggested_price"], sig["shares"])
            return (f"✅ 已記錄買進 {self.label(conn, sig['symbol'])} {sig['shares']} 股 @ {sig['suggested_price']}，"
                    f"停損價 {sig['stop_price']}\n成交價不同請回覆：/fill {signal_id} 價格 股數")

    def on_skip(self, signal_id):
        with self.connect() as conn:
            sig = db.get_signal(conn, signal_id)
            if sig is None:
                return "找不到這筆訊號"
            db.set_user_action(conn, signal_id, "skipped")
            return f"已略過 {self.label(conn, sig['symbol'])}"

    def on_sold(self, signal_id):
        with self.connect() as conn:
            sig = db.get_signal(conn, signal_id)
            if sig is None or sig["type"] not in SELL_TYPES or not sig["holding_id"]:
                return "找不到這筆賣出訊號"
            h = db.get_holding(conn, sig["holding_id"])
            if h["status"] == "closed":
                return "這筆持股已經平倉"
            price = sig["suggested_price"] or self.last_prices.get(h["symbol"]) or sig["price"]
            pnl = self.pnl(h, price)
            db.close_holding(conn, h["id"], price, sig["type"], pnl)
            db.set_user_action(conn, signal_id, "sold", price, h["shares"])
            for kind in ("STOP", "WARN", "SELL_SUGGEST", "TIME_EXIT"):
                db.resolve_notify(conn, h["symbol"], f"{kind}:{h['id']}")
            return (f"✅ 已記錄賣出 {self.label(conn, h['symbol'])} {h['shares']} 股 @ {price}，損益 {pnl:+.0f} 元\n"
                    f"成交價不同請回覆：/fill {signal_id} 價格")

    def on_fill(self, signal_id, price, shares=None):
        if price <= 0 or (shares is not None and shares <= 0):
            return "價格與股數必須大於 0"
        with self.connect() as conn:
            sig = db.get_signal(conn, signal_id)
            if sig is None:
                return "找不到這筆訊號"
            if sig["type"] == "BUY":
                h = db.find_holding_by_signal(conn, signal_id)
                if h is None:
                    return "還沒按「已買」，請先按按鈕"
                shares = shares or h["shares"]
                m = self.metrics(conn, h["symbol"])
                stop = strategy.initial_stop(price, h["kind"], self.cfg, h["ladder"], m["atr"] if m else None)
                db.update_holding(conn, h["id"], cost=price, shares=shares, high_since_entry=price,
                                  low_since_entry=price, stop_price=stop, ladder_stage=0)
                db.update_signal(conn, signal_id, actual_price=price, actual_shares=shares)
                return f"✅ 已更正 {self.label(conn, h['symbol'])}：{shares} 股 @ {price}，停損價 {stop}"
            if sig["type"] in SELL_TYPES and sig["holding_id"]:
                h = db.get_holding(conn, sig["holding_id"])
                if h["status"] != "closed":
                    return "這筆還沒按「已賣出」"
                pnl = self.pnl(h, price)
                db.update_holding(conn, h["id"], exit_price=price, net_pnl=pnl)
                db.update_signal(conn, signal_id, actual_price=price)
                return f"✅ 已更正賣出價 {price}，損益 {pnl:+.0f} 元"
            return "這種訊號不能更正成交價"

    def watchlist_text(self):
        self.reset_day()
        with self.connect() as conn:
            rows = db.get_watchlist(conn, self.day)
            if not rows:
                return "今天沒有觀察名單（非交易日，或沒有符合條件的標的）"
            ok, detail = self.market_state(conn)
            lines = [f"📋 今日觀察名單 {self.day}"]
            if not ok:
                lines.append(f"⚠️ 大盤偏弱（{self.cfg['market_filter']['symbol']} 在 {self.cfg['market_filter']['ma']} 日線下），今日不發買進訊號")
            for r in rows:
                m = self.metrics(conn, r["symbol"])
                flag = {"high": "⛔", "error": "⚠️"}.get(r["ai_risk"], "✅" if r["ai_risk"] else "•")
                extra = f"｜20MA {m['ma_mid']:.2f}｜RSI {m['rsi']:.0f}" if m and m["rsi"] is not None else ""
                note = f"｜{r['ai_note']}" if r["ai_note"] else ""
                lines.append(f"{r['rank']}. {flag} {self.label(conn, r['symbol'])} 分數 {r['score']:.2f}{extra}{note}")
            return "\n".join(lines)

    def market_price(self, conn, symbol):
        try:
            odd, regular, _ = self.market.quote_pair(symbol, self.meta(conn, symbol)["market"])
        except Exception:
            odd = regular = None
        for q in (regular, odd):
            if q and q.last:
                return q.last
        return self.price_of(conn, symbol)

    def price_of(self, conn, symbol):
        if self.last_prices.get(symbol):
            return self.last_prices[symbol]
        bars = db.get_bars(conn, symbol, limit=1)
        return bars[-1]["close"] if bars else None

    def portfolio(self, conn, ladder):
        holds = self.open_holdings(conn, ladder)
        prices = {h["symbol"]: self.price_of(conn, h["symbol"]) for h in holds}
        realized = db.realized_pnl(conn, "sim", ladder)
        eq = strategy.equity(holds, prices, realized, self.cfg)
        market_value = sum(h["shares"] * (prices[h["symbol"]] or h["cost"]) for h in holds)
        total = self.cfg["capital"]["total"] + realized + eq["unrealized"]
        return {"holds": holds, "prices": prices, "realized": realized, "unrealized": eq["unrealized"],
                "cash": eq["cash"], "market_value": market_value, "total": total,
                "ret": total / self.cfg["capital"]["total"] - 1}

    def sim_start(self, conn):
        row = conn.execute("SELECT MIN(entry_date) AS d FROM holdings WHERE mode = 'sim'").fetchone()
        return row["d"]

    def sim_report(self):
        today = config.today()
        with self.connect() as conn:
            capital = self.cfg["capital"]["total"]
            start = self.sim_start(conn)
            lines = [f"🤖 模擬交易詳報（虛擬本金 {capital:,} 元）"]
            if start:
                n = len(tradecal.trading_days_between(date.fromisoformat(start), today))
                lines.append(f"自 {start} 起第 {n} 個交易日")
                bars = [b for b in db.get_bars(conn, "0050", limit=400) if b["date"] >= start]
                if bars:
                    bench_now = self.price_of(conn, "0050") or bars[-1]["close"]
                    lines.append(f"同期 0050：{bench_now / bars[0]['close'] - 1:+.2%}")
            else:
                lines.append("還沒有任何模擬交易，開盤後條件符合才會自動買進")
            for lad in self.ladders:
                pf = self.portfolio(conn, lad)
                st = strategy.payoff_stats(db.closed_between(conn, "0000-01-01", today.isoformat(), "sim", lad))
                name = strategy.ladder_name(self.cfg, lad)
                wr = f"{st['win_rate']:.0%}" if st["win_rate"] is not None else "-"
                po = f"{st['payoff']:.2f}" if st["payoff"] is not None else "-"
                lines.append(f"\n{'━' * 8}\n{lad} {name}{'（主）' if lad == self.primary else '（對照）'}")
                lines.append(f"總資產 {pf['total']:,.0f}（{pf['ret']:+.2%}）｜現金 {pf['cash']:,.0f}｜持股市值 {pf['market_value']:,.0f}")
                lines.append(f"已實現 {pf['realized']:+,.0f}｜未實現 {pf['unrealized']:+,.0f}（皆已扣手續費與證交稅）")
                lines.append(f"已平倉 {st['trades']} 筆｜勝率 {wr}｜賺賠比 {po}")
                if pf["holds"]:
                    lines.append("持股：")
                for h in pf["holds"]:
                    px = pf["prices"][h["symbol"]]
                    chg = f"{px / h['cost'] - 1:+.2%}" if px else "-"
                    held = len(tradecal.trading_days_between(date.fromisoformat(h["entry_date"]), today)) - 1
                    pxt = f"{px:.2f}" if px else "-"
                    lines.append(f"• {self.label(conn, h['symbol'])} {h['shares']} 股｜{h['cost']:.2f} → {pxt}（{chg}）｜停損 {h['stop_price']:.2f}｜第 {held} 天")
                closed = conn.execute(
                    "SELECT * FROM holdings WHERE mode = 'sim' AND ladder = ? AND status = 'closed' ORDER BY exit_date DESC, id DESC LIMIT 5",
                    (lad,)).fetchall()
                if closed:
                    lines.append("最近平倉：")
                reasons = {"STOP": "停損/移動停利", "TIME_EXIT": "時間出場", "SELL_SUGGEST": "建議賣出"}
                for h in closed:
                    pct = h["exit_price"] / h["cost"] - 1
                    lines.append(f"• {h['exit_date'][5:]} {self.label(conn, h['symbol'])} {h['cost']:.2f} → {h['exit_price']:.2f}（{pct:+.2%}）{h['net_pnl']:+,.0f} 元｜{reasons.get(h['exit_reason'], h['exit_reason'])}")
            return "\n".join(lines)

    ADD_RE = re.compile(r"^\s*(\d{4,6}[A-Za-z]?)\s+(\d+)(?:\s+(\d+(?:\.\d+)?))?\s*$")

    def add_holding(self, text):
        m = self.ADD_RE.match(text)
        if not m:
            return "格式：代號 股數 成本，例如 2330 10 1050（成本可省略，會用目前零股價）"
        symbol, shares, cost = m.group(1).upper(), int(m.group(2)), m.group(3)
        if shares <= 0:
            return "股數必須大於 0"
        with self.connect() as conn:
            meta = self.meta(conn, symbol)
            if db.get_symbol(conn, symbol) is None:
                return f"找不到 {symbol}，請確認代號"
            note = ""
            if cost is not None:
                cost, note = self.per_share(conn, symbol, meta, float(cost), shares)
            if cost is None:
                odd, regular, _ = self.market.quote_pair(symbol, meta["market"])
                q = odd if odd and odd.last else regular
                if not q or not q.last:
                    return f"抓不到 {symbol} 目前價格，請把成本一起輸入，例如 {symbol} {shares} 價格"
                cost = q.last
            cost = float(cost)
            mt = self.metrics(conn, symbol)
            stop = strategy.initial_stop(cost, meta["kind"], self.cfg, self.live_ladder, mt["atr"] if mt else None)
            existing = [h for h in self.open_holdings(conn, mode="live") if h["symbol"] == symbol]
            if existing:
                h = existing[0]
                total = h["shares"] + shares
                avg = round((h["cost"] * h["shares"] + cost * shares) / total, 2)
                stop = strategy.initial_stop(avg, meta["kind"], self.cfg, self.live_ladder, mt["atr"] if mt else None)
                db.update_holding(conn, h["id"], shares=total, cost=avg, stop_price=max(stop, h["stop_price"]),
                                  high_since_entry=max(h["high_since_entry"], cost))
                return f"✅ 已加碼 {self.label(conn, symbol)}{note}：共 {total} 股，平均成本 {avg}，停損價 {max(stop, h['stop_price'])}"
            db.open_holding(conn, "live", self.live_ladder, symbol, meta["kind"], shares, cost, stop)
            return (f"✅ 已加入監控 {self.label(conn, symbol)} {shares} 股 @ {cost:.2f}{note}\n"
                    f"停損價 {stop}（-{1 - stop / cost:.2%}）｜{strategy.stop_text(self.cfg, self.live_ladder, meta['kind'])}\n"
                    f"盤中會幫你盯：停損預警、跌破停損、停損上移、重大訊息、除權息")

    def reference_price(self, conn, symbol, meta):
        if self.last_prices.get(symbol):
            return self.last_prices[symbol]
        try:
            odd, regular, _ = self.market.quote_pair(symbol, meta["market"])
            for q in (odd, regular):
                if q and q.last:
                    return q.last
        except Exception:
            pass
        bars = db.get_bars(conn, symbol, limit=1)
        return bars[-1]["close"] if bars else None

    def per_share(self, conn, symbol, meta, cost, shares):
        ref = self.reference_price(conn, symbol, meta)
        if shares > 1 and ref and cost > ref * 3 and abs(cost / shares / ref - 1) < abs(cost / ref - 1):
            each = round(cost / shares, 6)
            return each, f"（你輸入的 {cost:,.0f} 判斷為總金額，換算每股 {each:.2f}）"
        return cost, ""

    def remove_holding(self, holding_id):
        with self.connect() as conn:
            h = db.get_holding(conn, holding_id)
            if h is None or h["mode"] != "live" or h["status"] != "open":
                return "找不到這筆持股"
            db.close_holding(conn, h["id"], self.price_of(conn, h["symbol"]) or h["cost"], "REMOVED", None)
            return f"🗑 已停止監控 {self.label(conn, h['symbol'])}"

    def my_holdings(self):
        with self.connect() as conn:
            holds = self.open_holdings(conn, mode="live")
            if not holds:
                return "你目前沒有加入監控的持股，按「➕ 加入持股」新增", []
            lines, rows, total = ["📊 我的持股"], [], 0.0
            for h in holds:
                px = self.market_price(conn, h["symbol"])
                pnl = self.pnl(h, px) if px else 0
                total += pnl
                chg = f"{pnl / (h['cost'] * h['shares']):+.2%}" if px else "-"
                gap = f"｜距停損 {px / h['stop_price'] - 1:.2%}" if px else ""
                pxt = f"{px:.2f}" if px else "-"
                lines.append(f"• {self.label(conn, h['symbol'])} {h['shares']} 股｜成本 {h['cost']:.2f} → {pxt}（{chg}）\n  損益 {pnl:+,.0f}｜停損 {h['stop_price']:.2f}{gap}")
                rows.append([(f"🗑 移除 {h['symbol']}", f"rm:{h['id']}")])
            lines.append(f"合計損益 {total:+,.0f} 元（同元大 App：已扣預估賣出手續費與證交稅）")
            return "\n".join(lines), rows

    def query_text(self, symbol):
        with self.connect() as conn:
            meta = self.meta(conn, symbol)
            odd, regular, errors = self.market.quote_pair(symbol, meta["market"])
            m = self.metrics(conn, symbol)
            lines = [f"🔎 {self.label(conn, symbol)}"]
            for title, q in (("整股", regular), ("零股", odd)):
                if q:
                    change = f"{q.change_pct:+.2%}" if q.change_pct is not None else "-"
                    lines.append(f"{title} {q.last or '-'}（{change}）｜委買 {q.bid or '-'} / 委賣 {q.ask or '-'}")
            if not odd and not regular:
                lines.append(f"報價取得失敗：{errors[0] if errors else '未知原因'}")
            elif odd and regular and odd.last and regular.last and odd.last != regular.last:
                lines.append("（零股與整股是分開撮合的兩個市場，成交價不同是正常的；下單請看零股）")
            if m:
                rsi_text = f"{m['rsi']:.1f}" if m["rsi"] is not None else "-"
                lines.append(f"20MA {m['ma_mid']:.2f}｜60MA {m['ma_long']:.2f}｜RSI {rsi_text}｜20 日均成交額 {m['avg_value'] / 1e8:.2f} 億")
            else:
                lines.append("歷史資料不足")
            try:
                items = self.news_fn(symbol, meta["name"], self.cfg, self.get_announcements())[:5]
                for n in items:
                    lines.append(f"• [{n['level']}] {n['title']}（{n['source']}）")
                if not items:
                    lines.append("近期無白名單來源新聞")
            except news.NewsError as exc:
                lines.append(f"新聞取得失敗：{exc}")
            return "\n".join(lines)
