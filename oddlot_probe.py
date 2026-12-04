import csv
import sys
import time

import config
import market

SYMBOLS = [("2330", "TWSE"), ("0050", "TWSE"), ("2603", "TWSE"), ("3105", "TPEX")]


def main(minutes=270, interval=30):
    cfg = config.load_settings()
    secrets = config.load_secrets()
    providers = []
    if secrets.fugle_key:
        providers.append(market.FugleProvider(secrets.fugle_key))
    providers.append(market.MisProvider())
    out = config.BASE_DIR / "logs" / f"oddlot_probe_{config.today().isoformat()}.csv"
    out.parent.mkdir(exist_ok=True)
    end = time.time() + minutes * 60
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["time", "provider", "symbol", "oddlot", "last", "bid", "ask", "spread_pct", "ts", "error"])
        while time.time() < end:
            if not config.in_session(cfg):
                print(f"{config.now():%H:%M:%S} 非盤中，等待")
                time.sleep(interval)
                continue
            for p in providers:
                for sym, mkt in SYMBOLS:
                    for odd in (True, False):
                        try:
                            q = p.quote(sym, mkt, oddlot=odd)
                            row = [q.last, q.bid, q.ask, f"{q.spread_pct:.4f}" if q.spread_pct is not None else "", q.ts, ""]
                        except Exception as exc:
                            row = ["", "", "", "", "", str(exc)[:200]]
                        w.writerow([config.now().strftime("%H:%M:%S"), p.name, sym, odd] + row)
                        time.sleep(0.4)
            f.flush()
            print(f"{config.now():%H:%M:%S} 已記錄一輪 -> {out.name}", flush=True)
            time.sleep(interval)
    print(f"完成：{out}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 270)
