import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config
import db
import market
import tradecal


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 7, 9, 30, tzinfo=config.TZ)

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += timedelta(minutes=minutes)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(config, "now", c)
    monkeypatch.setattr(config, "today", lambda: c().date())
    monkeypatch.setattr(tradecal, "_holidays", set())
    return c


@pytest.fixture
def cfg():
    return config.load_settings()


def legacy(cfg):
    a = {**cfg["exit_profile"]["A"], "atr_mult": 2.0, "be_trigger": 0.06, "trail_activate": 0.06}
    return {**cfg, "exit_profile": {**cfg["exit_profile"], "A": a, "B": {"mode": "ladder", "time_exit_days": 20}}}


@pytest.fixture
def dbpath(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    return p


def series(n=90):
    return [round(100 + 0.25 * i + 3 * math.sin(i / 3), 2) for i in range(n)]


def seed(dbpath, clock, symbols=(("2330", "台積電", "stock"),)):
    end = clock().date()
    with db.connect(dbpath) as conn:
        for sym, name, kind in symbols:
            db.upsert_symbols(conn, [{"symbol": sym, "name": name, "market": "TWSE", "kind": kind}])
            closes = series()
            d = end - timedelta(days=1)
            rows = []
            for c in reversed(closes):
                while d.weekday() >= 5:
                    d -= timedelta(days=1)
                rows.append({"symbol": sym, "date": d.isoformat(), "open": c, "high": c, "low": c,
                             "close": c, "volume": 1_000_000, "value": 1_000_000_000})
                d -= timedelta(days=1)
            db.upsert_bars(conn, rows)


class FakeMarket:
    def __init__(self):
        self.prices = {}
        self.providers = [type("P", (), {"name": "fake"})()]
        self.failures = 0
        self.index = 0.0

    def set(self, symbol, last, bid=None, ask=None):
        self.prices[symbol] = market.Quote(symbol, last, bid or last, ask or last, None, None, None, True, "fake")

    def quotes(self, wanted):
        return {s: self.prices[s] for s, _ in wanted if s in self.prices}, []

    def quote_pair(self, symbol, market_name):
        q = self.prices.get(symbol)
        return q, q, ([] if q else ["no quote"])

    def index_change(self):
        return self.index

    @property
    def unhealthy(self):
        return False


PASS = {"verdict": "pass", "risk": "low", "summary": "近期無重大消息", "source_level": "-", "negative_a": False}


@pytest.fixture
def fake_market():
    return FakeMarket()


def make_engine(cfg, dbpath, fake_market, ai_result=PASS, mode="sim"):
    import engine
    cfg = {**cfg, "run": {**cfg["run"], "mode": mode}}
    secrets = config.Secrets("t", 1, "", "k")

    def ai_fn(*args, **kwargs):
        if isinstance(ai_result, Exception):
            raise ai_result
        return ai_result

    return engine.Engine(cfg, secrets, fake_market, db_path=dbpath,
                         news_fn=lambda *a, **k: [], ann_fn=lambda *a, **k: ([], []),
                         ai_fn=ai_fn, exdiv_fn=lambda: ([], []))
