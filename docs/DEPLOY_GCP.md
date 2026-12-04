# 部署到 Google Cloud（e2-micro 免費方案）

部署後 bot 會在雲端 24 小時運作，你的電腦關機也不影響。

## 費用

Google Cloud 免費方案每月提供一台 e2-micro，條件是：

- 區域：`us-west1`、`us-central1` 或 `us-east1`
- 硬碟：30GB 以內的標準永久磁碟（pd-standard）
- 對外網路流量每月 1GB 以內（這個 bot 遠低於此）

開通時需要綁信用卡，但符合上述條件不會收費。建議設預算提醒（步驟 7）。

> 免費額度以 Google 官方公告為準，申請前請自行確認最新條件。

## 1. 建立專案與主機

在本機安裝 [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) 後：

```bash
gcloud auth login
gcloud projects create <專案ID>
gcloud config set project <專案ID>
```

到 [Billing](https://console.cloud.google.com/billing) 把帳單帳戶連結到這個專案，然後：

```bash
gcloud services enable compute.googleapis.com
gcloud compute instances create tw-oddlot-bot \
  --zone=us-west1-b \
  --machine-type=e2-micro \
  --image-family=debian-12 --image-project=debian-cloud \
  --boot-disk-size=30GB --boot-disk-type=pd-standard
```

## 2. 安裝環境

```bash
gcloud compute ssh tw-oddlot-bot --zone=us-west1-b
```

連進主機後：

```bash
sudo apt-get update
sudo apt-get install -y python3-venv git
git clone https://github.com/<你的帳號>/tw-oddlot-bot.git ~/tw_oddlot_bot
cd ~/tw_oddlot_bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash deploy/add_swap.sh
```

`add_swap.sh` 會建立 2GB swap。e2-micro 只有 1GB 記憶體，沒有 swap 時記憶體用盡會讓整台主機當機。

## 3. 設定金鑰

```bash
cp .env.example .env
nano .env
```

填入 `TELEGRAM_BOT_TOKEN`、`GEMINI_API_KEY`（`FUGLE_API_KEY` 可留空）。存檔後先在 Telegram 傳任意訊息給你的 bot，再執行：

```bash
.venv/bin/python fill_chat_id.py
chmod 600 .env
```

## 4. 檢查與回補資料

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python selfcheck.py
nohup .venv/bin/python init_data.py > logs/init.log 2>&1 &
```

`init_data.py` 會回補約 2 年日線，在 e2-micro 上需要一段時間。查看進度：

```bash
tail -c 300 logs/init.log
pgrep -f init_data.py || echo DONE
```

## 5. 安裝成系統服務

出現 `DONE` 後：

```bash
bash deploy/install_service.sh
```

腳本會建立 `tw-oddlot-bot` systemd 服務，開機自動啟動、當掉 20 秒後自動重啟。看到 `active` 就完成了，到 Telegram 傳 `/start` 確認。

常用指令：

```bash
systemctl status tw-oddlot-bot
sudo systemctl restart tw-oddlot-bot
tail -f ~/tw_oddlot_bot/logs/bot.log
```

## 6. 更新程式

```bash
cd ~/tw_oddlot_bot
git pull
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests
sudo systemctl restart tw-oddlot-bot
```

## 7. 預算提醒（建議）

到 [Budgets & alerts](https://console.cloud.google.com/billing/budgets) 建立預算，例如 150 元，在 50%、90%、100% 時寄信通知。萬一設定超出免費額度，可以及早發現。

## 8. 回測（在本機跑）

不要在 e2-micro 上跑 `backtest.py`，記憶體不夠會讓主機當機。把資料庫抓回本機：

```bash
gcloud compute ssh tw-oddlot-bot --zone=us-west1-b --command="cd ~/tw_oddlot_bot && .venv/bin/python -c \"import sqlite3;s=sqlite3.connect('data/bot.db');d=sqlite3.connect('/tmp/bot.db');s.backup(d);d.close()\" && gzip -f /tmp/bot.db"
gcloud compute scp tw-oddlot-bot:/tmp/bot.db.gz . --zone=us-west1-b
gunzip bot.db.gz
python backtest.py bot.db
```

（Windows PowerShell 的引號規則不同，第一行建議在主機上 SSH 進去後執行。）

## 疑難排解

| 狀況 | 處理 |
| --- | --- |
| SSH 連不上、主機無回應 | 多半是記憶體用盡：`gcloud compute instances reset tw-oddlot-bot --zone=us-west1-b`，並確認已加 swap |
| bot 沒反應 | `systemctl status tw-oddlot-bot` 與 `tail -50 logs/bot.log` |
| 資料抓取失敗 | `.venv/bin/python selfcheck.py` 查看哪個來源有問題 |
| 首次 SSH 卡在主機金鑰確認 | 加上 `--strict-host-key-checking=no` |
