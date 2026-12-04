import sys

import config
import db
import strategy
from daily_data import metrics


def main(args, path=db.DB_PATH):
    cfg = config.load_settings()
    pairs = dict(zip(args[0::2], args[1::2]))
    with db.connect(path) as conn:
        for h in db.get_open_holdings(conn, "live"):
            if h["symbol"] not in pairs:
                continue
            each = round(float(pairs[h["symbol"]]) / h["shares"], 6)
            m = metrics(db.get_bars(conn, h["symbol"], limit=cfg["entry"]["ma_long"] + 40), cfg)
            stop = strategy.initial_stop(each, h["kind"], cfg, h["ladder"], m["atr"] if m else None)
            db.update_holding(conn, h["id"], cost=each, stop_price=stop, high_since_entry=max(h["high_since_entry"], each))
            print(f"{h['symbol']}: total {pairs[h['symbol']]} -> {each:.4f} per share, stop {stop}")


if __name__ == "__main__":
    main(sys.argv[1:])
