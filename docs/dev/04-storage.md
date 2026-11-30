# 4. 資料儲存

## SQLite（`storage/db.py`）

資料庫檔案：`data/simtrade.db`，第一次啟動時建立。

### 資料表

紀錄類資料表的欄位**直接由 dataclass 的欄位產生**，`id` 為 `INTEGER PRIMARY KEY`：

| 資料表 | 對應類別 | 內容 |
|---|---|---|
| `orders` | `Order` | 所有委託，含被拒絕的 |
| `fills` | `Fill` | 所有成交 |
| `lots` | `Lot` | 目前未平倉部位（整表重寫） |
| `closed_trades` | `ClosedTrade` | 所有平倉 |
| `cash_flows` | `CashFlow` | 所有資金異動 |
| `settings` | — | `key TEXT PRIMARY KEY, value TEXT`（JSON） |
| `bars` | `Bar` | 交易時段記錄的 1 分 K；主鍵為 `(product, start)`，另有 `trading_day` 索引 |

型別轉換：

| Python | SQLite |
|---|---|
| `Enum` | 成員名稱，例如 `"BUY"`、`"TRIGGER_FAILED"` |
| `datetime` / `date` | ISO 8601 字串 |
| `Decimal` | 字串 |
| `int` / `str` / `None` | 原樣 |

讀回時以 `typing.get_type_hints()` 取得欄位型別還原（含 `int | None` 這類聯集）。

**新增 dataclass 欄位時**：`_create_schema()` 比對 `PRAGMA table_info`，以 `ALTER TABLE … ADD COLUMN`
自動補上缺少的欄位（新欄位在舊資料中為 `NULL`，所以新欄位必須允許 `None` 或有預設值）。
需要推算舊資料的值時另外處理，例如 `orders.end_time`：

| 委託狀態 | 推算的 `end_time` |
|---|---|
| 全部成交 | 最後一筆成交的時間 |
| 已拒絕 | 下單時間 |
| 已觸發、觸發失敗 | 觸發出的市價單的下單時間 |
| 刪單、收盤取消、到期 | 下單所屬盤別的收盤時間（真正的時間沒有記錄） |

### `settings` 的鍵

| 鍵 | 內容 |
|---|---|
| `app` | `AppSettings` 的所有欄位；讀取時忽略不認得的鍵，缺少的鍵用預設值 |
| `contract_specs` | 每個商品可修改的欄位：`commission`、`original_margin`、`maintenance_margin`、`tax_rate` |
| `market_state` | `MarketState`：`last`、`reference`、`trading_day`、`day_close`、`direction` |
| `replay_run` | 只在回放練習紀錄檔（`data/replay_runs/*.db`）中，見下方「回放練習紀錄」 |

商品規格只儲存**可修改的欄位**，其餘（每點價值、名稱等）永遠來自 `DEFAULT_SPECS`。

## 即時寫入

`Storage.attach(engine)` 把 `flush()` 註冊為引擎監聽者，**每個引擎事件都會寫入並 commit**。
`flush()` 只寫有變化的部分：

| 資料 | 判斷方式 |
|---|---|
| 委託 | 與上次寫入時的 `(status, filled_qty, reason)` 比較，不同就 `INSERT OR REPLACE` |
| 成交、平倉、資金異動 | 只增不減的清單，寫入上次之後新增的項目 |
| 帳戶重置 | 已寫入的委託不在引擎中、或清單比上次寫入時短：清空委託、成交、平倉、資金異動四張表後全部重寫 |
| 部位 | 比較 `(lot.id, lot.qty)` 的快照，不同就整表刪除重寫 |

模擬行情狀態另外由主視窗每 10 秒、重設行情後、關閉時寫入。

## 1 分 K

| 元件 | 說明 |
|---|---|
| `BarRecorder`（`market/bars.py`） | `on_quote(q)` 依 `q.time` 的分鐘累積開高低收；量為報價累計量的增加值（累計量變小時視為 0，例如新交易日或換行情來源）。`take()` 回傳已完成的 K 棒加上形成中的 K 棒；`reset()` 結束形成中的 K 棒 |
| `Storage.save_bars(bars)` | `INSERT OR REPLACE`，形成中的 K 棒之後再存會覆蓋 |
| `Storage.load_bars(start, end, product=None)` | 依交易日範圍讀取，依商品、時間排序 |

寫入時機：每 10 秒（與模擬行情狀態一起）、切換行情來源時（先 `reset()`）、產生報表前、關閉程式時（先 `reset()`）。
只有 `engine.is_open()` 為真時才記錄，因此休市時程式啟動送出的報價不會產生 K 棒。
1 分 K 一天（日盤＋夜盤）約 1,140 筆 × 3 個商品，資料量很小。

`BarRecorder.take_flagged()` 另外回傳每根 K 棒是否**不完整**：開始記錄（或 `reset()`）後的第一根，
以及 `reset()` 時還在形成中的 K 棒。`AppContext.save_bars()` 把所有 K 棒存入 `bars`（報表用），
目前行情來源是 `ShioajiSource` 時，再以 `HistoryStore.add_live()` 複製到回放用的 `history.db`。

## 回放歷史資料（`storage/history.py`）

資料庫檔案：`data/history.db`，與帳戶資料庫分開，刪除後可以重新匯入。使用 WAL 模式：
CSV 匯入在背景執行緒以另一個連線寫入，視窗仍可讀取。設計討論見 [回放](09-replay.md)。

| 資料表 | 欄位 |
|---|---|
| `minute_bars` | `product, start, open, high, low, close, volume, contract, source, partial`；主鍵 `(product, start)`，`WITHOUT ROWID` |
| `sessions` | `product, open, first, last, bars, o, h, l, c, v, contract`；每個有資料的盤別一列，主鍵 `(product, open)`。`o h l c v` 是整盤的開高低收量、`contract` 是最後一分鐘的合約月份 |
| `meta` | `key, value`：`last_import_path`（上次匯入的 CSV）、`practice_balance`（練習起始資金） |

- `start` 為 `YYYY-MM-DD HH:MM` 字串（K 棒開始時間）。`source` 為 `csv` 或 `shioaji_live`。
- `sessions` 讓回放視窗不必掃描數百萬筆就能列出盤別。盤別以時間判斷（與 `replay.session_open()` 相同的規則，
  SQL 版本在 `_SESSION_SQL`）：08:45–13:44 為當天日盤；15:00 以後為當天夜盤；05:00 以前為前一天的夜盤。
  匯入後以 `rebuild_sessions()` 整個重建；即時 K 棒只更新受影響的盤別。
- 盤別彙總讓日 K 與多日 K 不必載入分鐘資料就有全部歷史。舊版的 `sessions` 沒有彙總欄位，開啟時偵測到就刪除重建（三百萬筆約 2 秒，只發生一次）。

| 方法 | 說明 |
|---|---|
| `write_csv_rows(product, rows)` | `INSERT OR REPLACE`：CSV 一律覆蓋 |
| `add_live(items)` | `(Bar, partial)`；`ON CONFLICT … DO UPDATE … WHERE source <> 'csv'`：不覆蓋 CSV，只更新自己；交易時段外的 K 棒略過 |
| `sessions(product)` / `minutes(product, first, last)` | 讀取盤別清單與時間範圍內的 1 分 K |
| `products()` | 有資料的商品，依 `PRODUCTS` 排序 |
| `get_meta(key)` / `set_meta(key, value)` | 讀寫 `meta` |

### CSV 匯入

`clean_rows(rows, stats)` 是純函式（第一列為欄位名稱），`import_csv(path, product, store, progress, cancelled)`
每 5 萬筆寫入並 commit 一次、回報進度（已讀位元組／檔案大小），每批之後檢查是否取消。

| 規則 | 計數欄位 |
|---|---|
| 缺少 `datetime, open, high, low, close, volume` 欄位時拋出 `CsvImportError`（`contract` 可省略） | — |
| 換月只往前：出現較新的 `contract` 後，較舊月份的列全部捨棄（字串比較，`YYYYMM`） | `dropped_roll` |
| 無法解析、秒數不為 0、價格不是整數、量為負、高低價不合理 | `invalid` |
| 時間不大於上一列（重複或未排序） | `unsorted` |
| 交易時段以外 | `out_of_hours` |

## 回放練習紀錄（`data/replay_runs/`）

每次練習一個檔案 `YYYYMMDD_HHMMSS.db`，使用與帳戶資料庫相同的 `Storage`（`attach()` 即時寫入），
`settings` 的 `replay_run` 鍵記錄 `product`（回放的價格序列）、`start`（起點盤別）、`created`、`balance`、`ended`。
練習結束時若一筆委託都沒有，檔案直接刪除。

使用者的 `TXF_RPT_minute.csv`（3,051,958 列）：匯入 3,041,437 筆、`dropped_roll` 10,521 筆、其他 0；
約 23 秒；資料庫約 176 MB；6,180 個盤別。

## 還原

`Storage.restore(engine)`：

1. `engine.restore(orders)`：委託 id 從最大值之後繼續編號。
2. `account.restore(fills, trades, flows, lots)`：重新計算帳戶餘額（見 [交易引擎](02-trading-engine.md#帳戶餘額不儲存)），各種 id 從最大值之後繼續。
3. 記錄目前狀態為「已寫入」，避免下一次 `flush()` 重寫所有資料。

還原的有效委託若已不屬於目前的盤別，會在第一次 `sync()` 失效。

## 偏好設定（`settings.py`）

```python
@dataclass
class AppSettings:
    seed_price: int = 38_000
    starting_balance: int = 100_000
    ignore_session_hours: bool = False
    feed_mode: str = "auto"         # auto / manual
    product: str = "TMF"
    qty: int = 1
    auto_center: bool = True
    report_dir: str = ""            # 空字串＝<程式資料夾>/reports
    data_source: str = "simulated"  # simulated / shioaji
```

新增偏好時只要在這裡加欄位與預設值；舊資料庫讀取時會自動使用預設值。

## 金鑰（`credentials.py`）

Shioaji 金鑰**不放在資料庫**。

| 項目 | 值 |
|---|---|
| 儲存位置 | `keyring`（Windows 上為 Windows 認證管理員） |
| 服務名稱 | `SimulationTrading.Shioaji` |
| 使用者名稱 | `api_key`、`secret_key` |
| 備援 | 環境變數 `SHIOAJI_API_KEY`、`SHIOAJI_SECRET_KEY` |

| 函式 | 說明 |
|---|---|
| `load()` | 先讀 keyring，兩個值都有才採用；否則讀環境變數；都沒有回傳 `None`。回傳的 `Credential.source` 為 `"keyring"` 或 `"env"` |
| `save(api_key, secret_key)` | 寫入 keyring；keyring 無法使用時拋出 `KeyringError` |
| `clear()` | 刪除兩個值；不存在時不報錯 |

測試以記憶體中的 keyring 取代真實的認證管理員，並清除上述環境變數（見 [測試](07-testing.md)）。
