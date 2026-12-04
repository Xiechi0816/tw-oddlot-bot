import logging
import time
from dataclasses import dataclass

import net
import sources

log = logging.getLogger(__name__)


@dataclass
class Quote:
    symbol: str
    last: float | None
    bid: float | None
    ask: float | None
    prev_close: float | None
    change_pct: float | None
    ts: str | None
    oddlot: bool
    source: str

    @property
    def spread_pct(self):
        if self.bid and self.ask:
            return (self.ask - self.bid) / self.bid
        return None


class ProviderError(Exception):
    pass


def _f(value):
    try:
        v = float(value)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


class FugleProvider:
    name = "fugle"

    def __init__(self, api_key):
        if not api_key:
            raise ProviderError("FUGLE_API_KEY missing")
        self.headers = {"X-API-KEY": api_key}

    def raw(self, symbol, oddlot):
        url = sources.FUGLE_QUOTE.format(symbol=symbol)
        params = {"type": "oddlot"} if oddlot else None
        try:
            return net.get_json(url, params=params, headers=self.headers, timeout=8, retries=1, backoff=1.0)
        except net.FetchError as exc:
            raise ProviderError(f"fugle {symbol}: {exc}") from exc

    def quote(self, symbol, market=None, oddlot=True):
        data = self.raw(symbol, oddlot)
        if not isinstance(data, dict) or "symbol" not in data:
            raise ProviderError(f"fugle {symbol}: unexpected payload {str(data)[:200]}")
        bids = data.get("bids") or []
        asks = data.get("asks") or []
        last_trade = data.get("lastTrade") or {}
        last = _f(data.get("lastPrice")) or _f(last_trade.get("price")) or _f(data.get("closePrice"))
        prev = _f(data.get("previousClose")) or _f(data.get("referencePrice"))
        change = data.get("changePercent")
        return Quote(
            symbol=symbol,
            last=last,
            bid=_f(bids[0].get("price")) if bids else _f(last_trade.get("bid")),
            ask=_f(asks[0].get("price")) if asks else _f(last_trade.get("ask")),
            prev_close=prev,
            change_pct=float(change) / 100 if change is not None else (last / prev - 1 if last and prev else None),
            ts=str(data.get("lastUpdated") or ""),
            oddlot=oddlot,
            source=self.name,
        )

    def index_change(self, index_symbol):
        data = self.raw(index_symbol, oddlot=False)
        change = data.get("changePercent") if isinstance(data, dict) else None
        if change is None:
            raise ProviderError(f"fugle index unexpected payload {str(data)[:200]}")
        return float(change) / 100


def _first_price(text):
    if not text or text == "-":
        return None
    for part in str(text).split("_"):
        v = _f(part)
        if v:
            return v
    return None


class MisProvider:
    name = "mis"

    def _channel(self, symbol, market):
        prefix = "otc" if market == "TPEX" else "tse"
        return f"{prefix}_{symbol}.tw"

    def quote(self, symbol, market=None, oddlot=True):
        url = (sources.MIS_ODD if oddlot else sources.MIS_QUOTE).format(channels=self._channel(symbol, market))
        try:
            payload = net.get_json(url, retries=1, timeout=8)
        except net.FetchError as exc:
            raise ProviderError(f"mis {symbol}: {exc}") from exc
        items = payload.get("msgArray") or []
        if not items:
            raise ProviderError(f"mis {symbol}: empty msgArray")
        item = items[0]
        last = _f(item.get("z")) or _first_price(item.get("pz"))
        bid = _first_price(item.get("b"))
        ask = _first_price(item.get("a"))
        prev = _f(item.get("y"))
        ref = last
        if ref is None and bid and ask:
            ref = (bid + ask) / 2
        return Quote(
            symbol=symbol, last=last or None, bid=bid, ask=ask, prev_close=prev,
            change_pct=(ref / prev - 1) if ref and prev else None,
            ts=item.get("t"), oddlot=oddlot, source=self.name,
        )

    def index_change(self, index_symbol):
        payload = net.get_json(sources.MIS_QUOTE.format(channels="tse_t00.tw"), retries=1, timeout=8)
        items = payload.get("msgArray") or []
        if not items:
            raise ProviderError("mis index empty")
        z, y = _f(items[0].get("z")), _f(items[0].get("y"))
        if not z or not y:
            raise ProviderError("mis index missing price")
        return z / y - 1


class MarketData:
    def __init__(self, cfg, secrets, providers=None):
        self.cfg = cfg["market"]
        self.providers = providers or self._build(secrets)
        self.failures = 0

    def _build(self, secrets):
        out = []
        for name in (self.cfg["provider"], self.cfg.get("fallback_provider")):
            if not name:
                continue
            try:
                out.append(FugleProvider(secrets.fugle_key) if name == "fugle" else MisProvider())
            except (ProviderError, ImportError) as exc:
                log.error("provider %s unavailable: %s", name, exc)
        if not out:
            raise ProviderError("no market data provider available")
        return out

    def quotes(self, symbols_with_market):
        result, errors = {}, []
        for symbol, market in symbols_with_market:
            for provider in self.providers:
                try:
                    result[symbol] = provider.quote(symbol, market, oddlot=True)
                    break
                except ProviderError as exc:
                    errors.append(str(exc))
            time.sleep(self.cfg["request_gap_seconds"])
        self.failures = 0 if result else self.failures + 1
        return result, errors

    def quote_pair(self, symbol, market):
        odd = regular = None
        errors = []
        for provider in self.providers:
            try:
                odd = odd or provider.quote(symbol, market, oddlot=True)
                time.sleep(self.cfg["request_gap_seconds"])
                regular = regular or provider.quote(symbol, market, oddlot=False)
                break
            except ProviderError as exc:
                errors.append(str(exc))
        return odd, regular, errors

    def index_change(self):
        for provider in self.providers:
            try:
                return provider.index_change(self.cfg["index_symbol"])
            except (ProviderError, net.FetchError) as exc:
                log.warning("index change failed: %s", exc)
        return None

    @property
    def unhealthy(self):
        return self.failures >= self.cfg["max_consecutive_failures"]
