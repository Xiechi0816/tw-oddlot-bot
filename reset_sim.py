import db


def main():
    with db.connect() as conn:
        counts = [conn.execute(f"DELETE FROM {t} WHERE mode = 'sim'").rowcount
                  for t in ("holdings", "signals", "equity_snapshots")]
    print(f"reset sim: holdings {counts[0]}, signals {counts[1]}, snapshots {counts[2]}")


if __name__ == "__main__":
    main()
