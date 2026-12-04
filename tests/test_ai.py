import json

import ai
import net


def reply(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


def test_fallback_to_next_model(cfg, monkeypatch):
    calls = []

    def fake(url, payload, timeout, headers):
        calls.append(url)
        if "3.8" in url:
            raise net.FetchError("503 Server Error")
        return reply({"risk": "low", "negative_a": False, "summary": "近期無重大消息"})

    monkeypatch.setattr(ai.net, "post_json", fake)
    items = [{"level": "B", "source": "中央社", "date": "", "title": "x"}]
    res = ai.buy_check("2330", "台積電", items, cfg, "k")
    assert res["verdict"] == "pass" and len(calls) == 2 and "3.6-flash" in calls[1]


def test_all_models_fail(cfg, monkeypatch):
    def fake(*a, **k):
        raise net.FetchError("timeout")

    monkeypatch.setattr(ai.net, "post_json", fake)
    items = [{"level": "B", "source": "中央社", "date": "", "title": "x"}]
    try:
        ai.buy_check("2330", "台積電", items, cfg, "k")
        raise AssertionError("should fail")
    except ai.AIError as exc:
        assert str(exc).count("timeout") == 3


def test_legacy_single_model(cfg):
    legacy = {**cfg, "ai": {"model": "gemini-x", "timeout_seconds": 1}}
    assert ai.models_of(legacy) == ["gemini-x"]
