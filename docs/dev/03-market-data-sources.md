# 3. 行情來源

使用者層面的說明見 [使用者指南 → 行情來源](../user/06-market-data.md)。

## 介面：`MarketDataSource`（`market/source.py`）

程式其他部分只依賴這個 `QObject` 子類別：

| 成員 | 說明 |
|---|---|
| `quotes_updated = pyqtSignal(list)` | 一批 `Quote`；**必須在 Qt 主執行緒發出** |
| `status_changed = pyqtSignal(str, bool)` | 狀態文字、是否正常 |
| `name` / `status` / `healthy` | 名稱、目前狀態文字、是否正常 |
| `start()` | 開始產生報價 |
| `stop(wait=False)` | 停止；`wait=True` 時等待清理完成（程式關閉時使用） |
| `current()` | 各商品目前的報價（啟動與切換來源時用來立即顯示） |
| `check_roll()` | 每秒呼叫一次；需要自行處理換交易日的來源才覆寫 |
| `_set_status(text, healthy)` | 更新狀態並發出 `status_changed` |

`Quote.reference` 決定漲跌停與報價區的範圍；`bids` / `asks` 決定市價與限價成交價，
所以一個行情來源至少要提供 `last`、`reference`，並盡量提供最佳一檔。

## 模擬行情

### `SimulatedMarket`（`market/simulated.py`，純 Python）

| 成員 | 說明 |
|---|---|
| `state: MarketState` | `last`、`reference`、`trading_day`、`day_close`、`direction`；可序列化以便重啟後接續 |
| `volumes` | 各商品總量（不儲存，重啟歸零） |
| `step(now)` | 自動行情一步：50% 不變、40% ±1、10% ±2；另有 2% 機率跳 ±3～8 |
| `move(ticks, now)` / `set_price(price, now)` | 手動移動；價格限制在漲跌停內 |
| `reset(price, now)` | 重設行情：成交價、參考價、日盤收盤價都設為 `price` |
| `roll(now)` | 若 `now` 屬於新的交易日：參考價改為 `day_close`、總量歸零，回傳 `True` |
| `quotes(now)` / `limits()` | 產生三個商品的 `Quote` / 目前漲跌停 |

規則：

- 三個商品共用 `state.last`；量與五檔各自隨機。
- 只有日盤的價格會更新 `day_close`，因此夜盤的參考價是當天日盤的收盤價。
- 五檔：`direction > 0`（上一步往上）時 `ask1 = last`、`bid1 = last − 1`；否則 `bid1 = last`、`ask1 = last + 1`。
  每檔數量 1–15，超出漲跌停的檔位不產生。
- 每次 `set_price` 各商品總量增加 1–20。

### `SimulatedSource`（`market/source.py`）

把 `SimulatedMarket` 包成 `MarketDataSource`：

- 單次 `QTimer`，每次觸發後以 100–500 ms 的隨機間隔重新排程。
- `mode == "auto"` 且 `is_open()` 為真時呼叫 `step()` 並發出報價；`"manual"` 時不自動跳動。
- `move()` / `set_price()` 在休市時回傳 `False`（介面據此顯示「非交易時段，行情未開放」）。
- `check_roll()` 換交易日時重新發出報價（新的參考價與漲跌停）。
- `is_open` 是注入的 `engine.is_open`，所以「忽略交易時段」同時影響下單與行情。

## Shioaji 即時行情（`market/shioaji_source.py`）

設計參考了 `forecast_eval` 實盤程式在真實連線中驗證過的做法。

### 安全性

```python
api = sj.Shioaji(simulation=True)
api.login(api_key=..., secret_key=..., subscribe_trade=False)
```

- `simulation=True` 寫死在程式中，沒有設定可以改變。Shioaji 不提供讀回模式的方法
  （`api.simulation` 讀回為 `None`），所以建構參數就是唯一的保證。
- `subscribe_trade=False`：不接收委託回報。
- 整個專案沒有呼叫 `place_order` / `cancel_order` / `update_order` / `activate_ca`。

### 合約解析

`resolve_near_month(api, root)` 依序嘗試：

1. `api.Contracts.Futures.<root>`（已在實盤驗證過的路徑）
2. `api.contracts.futures.<root>`（新 API，作為備援）

在根容器中找 `<root>R1`（近月別名，例如 `TXFR1`）。查找同時嘗試屬性與索引，並攔截
`AttributeError`、`KeyError`、`TypeError`：容器的 `__getattr__` 查不到時會拋出 `KeyError`。

| 商品 | 根代碼 | 別名 |
|---|---|---|
| TX | TXF | TXFR1 |
| MTX | MXF | MXFR1 |
| TMF | TMF | TMFR1 |

**回報中的代碼是實際月份**（例如 `TXFL6`），不是別名。因此 `product_of(code)` 以前三碼對應商品。
解析後的實際代碼存在 `source.contract_codes`。

### 連線流程（`_connect`，背景執行緒）

1. 建立 `Shioaji(simulation=True)` 並登入。
2. 解析三個商品；全部找不到時視為失敗，部分找不到時在狀態文字中註明。
3. 以合約的 `reference` 預先放入參考價。
4. `api.snapshots(...)` 取一次快照：`close`、`change_price`（參考價＝`close − change_price`）、
   `total_volume`、`buy_price` / `sell_price` 與量。失敗時略過。
5. 註冊回呼：`on_tick_fop_v1`、`on_bidask_fop_v1`、`on_session_down`。
6. 每個合約訂閱 `QuoteType.Tick` 與 `QuoteType.BidAsk`（推播，不輪詢；快照會消耗流量額度）。
7. 若連線途中已呼叫 `stop()`，立即拆除連線。
8. 把「已連線」狀態放入佇列。

任何例外都轉為「Shioaji 連線失敗：<訊息>」。

### 執行緒與佇列

- 回呼 `_on_tick`、`_on_bidask`、`_on_session_down` **只做 `queue.put`**。
  回呼接受 `(data)` 或舊版的 `(exchange, data)`，一律取最後一個參數。
- 主執行緒每 100 ms 呼叫 `drain()`：取出所有訊息、更新 `QuoteBook`、只對有變動的商品發出一次 `quotes_updated`。
- 單筆訊息格式錯誤時略過，不中斷行情。

### `QuoteBook`

純資料類別，把 Shioaji 訊息轉為 `Quote`，可直接用假物件測試：

| 方法 | 說明 |
|---|---|
| `seed(product, reference, last, volume, bids, asks)` | 連線時的初始值；沒有成交時以參考價當成交價 |
| `on_tick(tick)` | `last = close`、`reference = close − price_chg`、`volume = total_volume`；`simtrade` 試撮略過 |
| `on_bidask(ba)` | `bid_price` / `bid_volume`、`ask_price` / `ask_volume` 配對，去掉價格或量為 0 的檔位 |
| `quote(product, now)` | 有成交價與參考價時才回傳 `Quote` |

欄位名稱以 shioaji 1.7.7 的 `TickFOPv1`、`BidAskFOPv1`、`Snapshot`、`Future` 實際內省結果為準。

### 停止

`stop()` 停止消化計時器，在背景執行緒取消訂閱並登出。`wait=True` 時最多等 5 秒。

### 版本

`forecast_eval` 的 `pyproject.toml` 寫 `shioaji==1.7.2`，但其環境實際安裝 1.7.6，兩者都已不在 PyPI。
本專案使用目前最接近的 **1.7.7**。

### 尚未在真實連線中驗證

- 與真實 Shioaji 伺服器的連線（測試只使用假的 `shioaji` 模組）。
- 模擬模式是否提供與正式環境相同的即時行情（依 `forecast_eval` 的經驗推斷是）。
- `TMF` 根代碼在 Shioaji 合約表中是否存在。

## 切換行情來源（`MainWindow.switch_source`）

1. 中斷舊來源的訊號並 `stop()`。
2. `ctx.bars.reset()` 與 `ctx.save_bars()`：結束形成中的 1 分 K（標記為不完整）並儲存，避免兩個來源的價格混進同一根；
   此時 `ctx.source` 仍是舊來源，所以舊來源是 Shioaji 時，這些 K 棒也會複製到 `history.db`。
3. `cancel_orders=True` 時 `engine.cancel_all("切換行情來源")`（重新連線時為 `False`）。
4. `ctx.make_source()` 建立新來源，`_install_source()` 接上訊號、`start()`、以 `current()` 立即更新。
5. 依來源類型啟用 / 停用選單（模擬行情專用的項目、重新連線）。

## 新增一種行情來源

例如另一家券商的即時行情。（歷史 K 線回放不是行情來源，而是獨立的回放視窗，見 [回放](09-replay.md)。）

1. 在 `simtrade/market/` 新增類別，繼承 `MarketDataSource`。
2. 實作 `start()`、`stop(wait=False)`、`current()`；需要時覆寫 `check_roll()`。
3. 一律在 Qt 主執行緒發出 `quotes_updated`。若資料來自其他執行緒，比照 `ShioajiSource` 用佇列＋計時器。
4. 每個 `Quote` 提供 `last`、`reference`（決定漲跌停）以及盡量完整的 `bids` / `asks`。
   沒有對手價時，市價單會被拒絕「無對手報價」。
5. 在 `AppSettings.data_source` 加上新的值，在 `AppContext.make_source()` 建立它。
6. 在 `SettingsDialog._build_source_tab()` 加上選項，並在 `_apply_source()` 判斷是否變更。
7. `MainWindow._update_feed_actions()` 以 `isinstance(source, SimulatedSource)` 判斷是否啟用手動行情功能；
   若新來源也支援手動控制，需要一併調整。
8. 參考 `tests/test_shioaji.py` 撰寫測試。
