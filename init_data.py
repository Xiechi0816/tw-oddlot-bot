import logging
import sys

import config
import daily_data
import db
import tradecal


def main():
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    cfg = config.load_settings()
    db.init_db()
    holidays = tradecal.load_holidays(refresh=True)
    print(f"休市日 {len(holidays)} 天")

    def progress(i, n, d):
        print(f"\r回補 {i}/{n}  {d}", end="", flush=True)

    with db.connect() as conn:
        if "--reset-tpex" in sys.argv:
            conn.execute("DELETE FROM daily_bars WHERE symbol IN (SELECT symbol FROM symbols WHERE market = 'TPEX')")
            conn.execute("DELETE FROM fetch_log WHERE market = 'TPEX'")
            conn.execute("DELETE FROM watchlist")
            conn.commit()
            print("已清除櫃買中心歷史資料，重新回補")
        daily_data.backfill(conn, cfg, progress=progress)
        print()
        target, picks, warnings = daily_data.run_after_close(conn, cfg)
        print(f"最新資料日 {db.latest_bar_date(conn)}，可交易標的 {len(db.tradable_symbols(conn))} 檔")
        print(f"{target} 觀察名單 {len(picks)} 檔：" + "、".join(p["symbol"] for p in picks))
        for w in warnings:
            print(f"警告：{w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
