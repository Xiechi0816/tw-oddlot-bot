import sys

import config
import net


def main():
    path = config.BASE_DIR / ".env"
    secrets = config.load_secrets()
    if not secrets.telegram_token:
        print("TELEGRAM_BOT_TOKEN 是空的，請先填入並存檔")
        return 1
    try:
        data = net.get_json(f"https://api.telegram.org/bot{secrets.telegram_token}/getUpdates", retries=1)
    except net.FetchError as exc:
        print("Telegram 連線失敗（token 可能貼錯）：" + str(exc).replace(secrets.telegram_token, "***"))
        return 1
    chats = [u["message"]["chat"] for u in data.get("result", []) if "message" in u and u["message"]["chat"]["type"] == "private"]
    if not chats:
        print("找不到任何私訊，請先在 Telegram 傳一句 hi 給你的 bot，再重新執行")
        return 1
    chat = chats[-1]
    lines = path.read_text(encoding="utf-8").splitlines()
    out, done = [], False
    for line in lines:
        if line.strip().startswith("TELEGRAM_CHAT_ID="):
            out.append(f"TELEGRAM_CHAT_ID={chat['id']}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"TELEGRAM_CHAT_ID={chat['id']}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"已設定 TELEGRAM_CHAT_ID={chat['id']}（{chat.get('first_name', '')}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
