# 服務需求、更新頻率與趕上名額機率分析

回應老師的建議：分析這個服務真正的需求、多久更新一次資料、搶到名額的機率。

報告（含圖表與各站數據）：https://claude.ai/artifact/NwLjB2Ytj37sbLZTNsFtMP

## 主要結論（2026-12-06 匯出，19 個完整日）

- **需求：** 釋位有 94% 是普通重機，重機未來場次 86% 額滿。熱門 108 組裡只有 18 組「常額滿又常釋位」，卻占熱門釋位的 70%。
- **更新頻率：** 現在每組約 10 分鐘掃一次。改 1 分鐘，每 100 個名額多趕上 7–9 個；改 60 分鐘少 17–24 個。總請求量不變、改成依各組釋位頻率分配（1.5–15 分鐘），估計多趕上 5–7 個。
- **搶到機率：** 收到通知後 5 分鐘內行動，約 57–77% 的釋位還在（兩種存活模型的區間）。行動時間從 15 分鐘縮到 5 分鐘，多趕上約 14 個，比掃描頻率影響更大。

## 資料

原始資料（`data/`，約 23 MB）不進 git，見 `.gitignore`。要重跑請向組員索取 `slot_event` CSV 匯出，或依下方步驟自行匯出與抓快照。
`results/` 是已算好的結果，不用重跑就能看。

## 重跑

需要 Python 3、numpy、scipy。在本資料夾執行：

```bash
python -m unittest test_model -v
python analyze.py data/20261126 > results/20261126.txt
```

要分析新的資料（Git Bash）：

```bash
bash fetch.sh data/20261201
python analyze.py data/20261201
```

同一份快照的各站必須在同一天（台灣時間）抓完，否則 `analyze.py` 會停下來。

### 用 slot_event 匯出（完整事件，建議）

從單機版 Postgres 匯出 `public.slot_event` 成 CSV（欄位：id, license_type, dmv_no, exam_date, sec_key, kind,
old_quota, new_quota, at, run_id）。再抓一份當天的 API 快照提供「目前場次表」，然後轉換並分析：

```bash
bash fetch.sh data/20261206api
python convert_csv.py data/20261206/slot_event.csv data/20261206api data/20261206b "2026-12-06 21:55"
python analyze.py data/20261206b > results/20261206b.txt
```

`convert_csv.py` 的引數是：事件 CSV、提供站別與場次的快照資料夾、輸出資料夾、匯出時間（台灣時間）。
有 `run_id` 的列（replay 實驗）會略過。

## 檔案

| 檔案 | 內容 |
|---|---|
| `model.py` | 存活模型（修正「兩次掃描之間就消失的名額看不到」）、趕上機率、請求分配 |
| `analyze.py` | 讀快照，輸出 `results/<日期>.json` 與文字摘要 |
| `test_model.py` | 用已知答案的模擬資料檢查 `model.py` |
| `fetch.sh` | 從公開 API 抓快照 |
| `chart_data.py` | 約 20 秒；輸出「圖表」頁用的數據到 `results/chartdata.json` |
| `convert_csv.py` | 把 `slot_event` CSV 轉成 `analyze.py` 讀得懂的格式 |
| `data/20261126/` | 2026-11-26 的 36 站 API 快照（只有最近 200 筆事件） |
| `data/20261206/` | 12/06 匯出的 `slot_event.csv`（37,936 筆）與用舊場次表轉出的版本 |
| `data/20261206api/`、`data/20261206b/` | 12/06 的 API 快照（場次表）與「CSV＋新場次表」轉出的版本，目前報告使用 `20261206b` |

## 重要限制

- API 的 `/api/station` 每站只回最近 200 筆事件，所以用 API 快照時存活時間偏向近期。改用 CSV 匯出就沒有這個限制。
- 系統的變化事件只保留 30 天。11/16 起的資料約 12/16 開始被刪，請定期匯出並保存 CSV。
- CSV 沒有「目前場次表」，額滿比例與共用名額判斷依賴同日的 API 快照，只代表當下。
- 共用名額的判斷（`mirrors()`）依據單一快照的名額相同，加上期間內釋位次數接近。改掃描策略前應長期驗證。
- `results/station_all.*`、`station_other.md`（各站數據表）是分析時用一次性指令另外產生的，沒有對應的腳本；數字來自 `analyze.py` 的各站存活估計。
