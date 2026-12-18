# 台股雷達公開資料

- `tw_radar.json`：台股中小股高週轉雷達結果，由本庫 `.github/workflows/tw-radar.yml` 自動更新。
- `scripts/`、`tests/`：掃描程式與測試（只用 Python 標準庫，不含任何金鑰）。
- 每次發佈把整個庫壓成單一 commit 強制覆蓋 main，不累積歷史；要改程式請在排程空檔推送。
