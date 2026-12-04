import json
import logging

import net
import sources

log = logging.getLogger(__name__)

RISKS = ("low", "mid", "high")


class AIError(Exception):
    pass


def models_of(cfg):
    models = cfg["ai"].get("models") or [cfg["ai"]["model"]]
    return [m for m in models if m]


def call_gemini(prompt, cfg, api_key):
    if not api_key:
        raise AIError("GEMINI_API_KEY missing")
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    errors = []
    for model in models_of(cfg):
        try:
            data = net.post_json(sources.GEMINI.format(model=model), payload,
                                 timeout=cfg["ai"]["timeout_seconds"], headers={"x-goog-api-key": api_key})
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            result = json.loads(text)
            if errors:
                log.warning("gemini fell back to %s after: %s", model, " | ".join(errors))
            return result
        except (net.FetchError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            errors.append(f"{model}: {str(exc)[:120]}")
    raise AIError("gemini failed: " + " | ".join(errors))


def _news_block(items):
    lines = []
    for i, n in enumerate(items, 1):
        lines.append(f"{i}. [{n['level']}級|{n['source']}|{n['date']}] {n['title']}")
    return "\n".join(lines) if lines else "（無）"


RULES = """你是台股風險審查員，只判斷「近期消息面是否有明顯利空」，不預測股價、不給買賣建議。
來源等級：A 級 = 公開資訊觀測站官方公告；B 級 = 主流財經媒體報導。
判斷規則：
- 只依據提供的新聞，不得自行補充或臆測未提供的事件。
- negative_a = 是否存在「A 級來源」證實的實質利空（例如：虧損擴大、財報延遲、重大訴訟、停工、減資、經營權糾紛、違約）。
- risk = low / mid / high。只有 B 級利空時，risk 最高為 mid。
- summary = 一句繁體中文，30 字以內，說明最關鍵的一則消息；沒有相關消息就寫「近期無重大消息」。
只輸出 JSON，不要其他文字。"""


def buy_check(symbol, name, items, cfg, api_key):
    if not items:
        return {"verdict": "pass", "risk": "low", "summary": "近期無重大消息", "source_level": "-", "negative_a": False}
    prompt = f"""{RULES}

標的：{symbol} {name}
近期新聞：
{_news_block(items)}

輸出格式：{{"risk": "low|mid|high", "negative_a": true|false, "summary": "..."}}"""
    result = call_gemini(prompt, cfg, api_key)
    return normalise(result, items)


def normalise(result, items):
    if not isinstance(result, dict):
        raise AIError(f"unexpected AI output: {result}")
    risk = str(result.get("risk", "")).lower()
    if risk not in RISKS:
        raise AIError(f"invalid risk value: {result}")
    has_a = any(n["level"] == "A" for n in items)
    negative_a = bool(result.get("negative_a")) and has_a
    if not negative_a and risk == "high":
        risk = "mid"
    summary = str(result.get("summary", "")).strip()[:60] or "（無摘要）"
    verdict = "block" if negative_a and risk in ("mid", "high") else "pass"
    level = "A" if negative_a else ("B" if any(n["level"] == "B" for n in items) else "A")
    return {"verdict": verdict, "risk": risk, "summary": summary, "source_level": level, "negative_a": negative_a}


def premarket_scan(entries, cfg, api_key):
    results = {}
    for symbol, name, items in entries:
        try:
            results[symbol] = buy_check(symbol, name, items, cfg, api_key)
        except AIError as exc:
            log.warning("premarket AI failed for %s: %s", symbol, exc)
            results[symbol] = None
    return results
