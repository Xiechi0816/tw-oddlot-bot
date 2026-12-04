import logging
import time

import requests

log = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9",
}

_session = requests.Session()
_session.headers.update(HEADERS)


class FetchError(Exception):
    pass


def get(url, timeout=15, retries=2, backoff=2.0, params=None, headers=None):
    last = None
    for attempt in range(retries + 1):
        try:
            resp = _session.get(url, timeout=timeout, params=params, headers=headers)
            if resp.status_code == 429:
                raise FetchError(f"429 from {url}")
            resp.raise_for_status()
            return resp
        except (requests.RequestException, FetchError) as exc:
            last = exc
            log.warning("fetch failed (%s/%s) %s: %s", attempt + 1, retries + 1, url, exc)
            if attempt < retries:
                time.sleep(backoff * (attempt + 1))
    raise FetchError(str(last))


def get_json(url, **kwargs):
    resp = get(url, **kwargs)
    try:
        return resp.json()
    except ValueError as exc:
        raise FetchError(f"non-json response from {url}: {resp.text[:200]}") from exc


def post_json(url, payload, timeout=30, headers=None):
    try:
        resp = _session.post(url, json=payload, timeout=timeout, headers=headers)
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise FetchError(str(exc)) from exc
