import os
import tomllib
from dataclasses import dataclass
from datetime import datetime, date, time
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).parent
TZ = ZoneInfo("Asia/Taipei")


def load_env(path=BASE_DIR / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Secrets:
    telegram_token: str
    telegram_chat_id: int
    fugle_key: str
    gemini_key: str


def load_secrets():
    load_env()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    return Secrets(
        telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=int(chat) if chat.lstrip("-").isdigit() else 0,
        fugle_key=os.environ.get("FUGLE_API_KEY", "").strip(),
        gemini_key=os.environ.get("GEMINI_API_KEY", "").strip(),
    )


def load_settings(path=BASE_DIR / "config.toml"):
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    validate(cfg)
    return cfg


def validate(cfg):
    mode = cfg["run"]["mode"]
    if mode not in ("sim", "live"):
        raise ValueError(f"run.mode must be sim or live, got {mode}")
    for ladder in set(cfg["run"]["sim_ladders"]) | {cfg["run"]["live_ladder"]}:
        prof = cfg["exit_profile"][ladder]
        if prof["mode"] not in ("trend", "ladder"):
            raise ValueError(f"exit_profile.{ladder}.mode must be trend or ladder")
        if prof["mode"] == "trend":
            continue
        for kind in ("stock", "etf"):
            stages = cfg["ladder"][ladder][kind]
            triggers = [s["trigger"] for s in stages]
            if triggers != sorted(triggers):
                raise ValueError(f"ladder {ladder}.{kind} triggers must be ascending")
            for s in stages:
                if s["kind"] not in ("fixed", "trail"):
                    raise ValueError(f"ladder {ladder}.{kind} kind must be fixed or trail")
    cap = cfg["capital"]
    if cap["per_position"] * cap["max_positions"] > cap["total"]:
        raise ValueError("per_position * max_positions exceeds total capital")
    if cap["circuit_breaker"] >= 0:
        raise ValueError("circuit_breaker must be negative")


def now():
    return datetime.now(TZ)


def today():
    return now().date()


def parse_hhmm(text):
    h, m = text.split(":")
    return time(int(h), int(m), tzinfo=TZ)


def in_session(cfg, at=None):
    at = at or now()
    open_t = parse_hhmm(cfg["schedule"]["market_open"]).replace(tzinfo=None)
    close_t = parse_hhmm(cfg["schedule"]["market_close"]).replace(tzinfo=None)
    return open_t <= at.time() <= close_t


def to_roc(d: date, sep="/"):
    return f"{d.year - 1911}{sep}{d.month:02d}{sep}{d.day:02d}"


def from_roc(text):
    text = text.strip().replace("年", "/").replace("月", "/").replace("日", "")
    for sep in ("/", "-", "."):
        if sep in text:
            y, m, d = text.split(sep)[:3]
            return date(int(y) + 1911, int(m), int(d))
    if len(text) == 7:
        return date(int(text[:3]) + 1911, int(text[3:5]), int(text[5:7]))
    if len(text) == 8:
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    raise ValueError(f"unrecognised date {text}")
