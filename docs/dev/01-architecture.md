# 1. 架構總覽

## 技術選擇

| 項目 | 選擇 |
|---|---|
| 語言 | Python ≥ 3.12（開發環境 3.13） |
| 介面 | PyQt6 |
| 儲存 | SQLite（標準函式庫 `sqlite3`） |
| 報表 | Jinja2 樣板 → 單一 HTML 檔 |
| 即時行情 | shioaji 1.7.7（選用） |
| 金鑰 | keyring（Windows 認證管理員） |
| 測試 | pytest，UI 以 `QT_QPA_PLATFORM=offscreen` 執行 |

## 目錄結構

```
SimulationTrading/
  main.py                   進入點：建立 QApplication、AppContext、MainWindow
  run.bat                   以 pythonw 啟動（無命令列視窗）
  requirements.txt
  pyproject.toml            pytest 設定（pythonpath、testpaths）
  simtrade/
    app.py                  AppContext 與 build_context()：組裝所有物件
    settings.py             AppSettings（使用者偏好）
    credentials.py          Shioaji 金鑰（keyring ＋ 環境變數）
    core/                   純 Python、無 Qt 相依
      models.py             資料型別：Order、Fill、Lot、ClosedTrade、CashFlow、Quote 與列舉
      calendar.py           交易時段、交易日歸屬、休市日
      contracts.py          商品規格、近月代碼、結算日、漲跌停、期交稅
    trading/                純 Python
      account.py            現金、先進先出部位、損益
      engine.py             委託、撮合、觸價、時段失效、到期結算、保證金、強制平倉
      replay_engine.py      回放練習的撮合規則（以 1 分 K 撮合）
      review.py             檢討：某個時間點的帳戶、委託線、成交標記（純 Python）
    market/
      bars.py               BarRecorder：從報價記錄 1 分 K（純 Python）
      replay.py             回放：盤別判斷、K 棒合併、均線、游標（純 Python）
      simulated.py          模擬行情（純 Python）
      source.py             MarketDataSource（Qt 介面）與 SimulatedSource
      shioaji_source.py     ShioajiSource 與 QuoteBook
    storage/
      db.py                 SQLite 結構、即時寫入、還原
      history.py            回放用的 history.db、CSV 匯入
    report/
      builder.py            報表指標與輸出
      template.html.j2      HTML 樣板
    ui/
      main_window.py        主視窗、選單、計時器、下單動作
      ladder.py             報價階梯 LadderModel ＋ LadderView
      dialogs.py            設定、產生報表、行情控制
      replay_window.py      回放視窗（練習／瀏覽／檢討）、練習紀錄、背景匯入
      replay_panels.py      回放的下單面板與檢討面板
      common.py             兩個視窗共用的標籤與格線
      candle_chart.py       K 線圖（QPainter）
      theme.py              顏色與樣式表
  tests/                    pytest
  data/                     simtrade.db、history.db、replay_runs/、holidays.json（執行時產生，不納入版控）
  reports/                  產生的報表（不納入版控）
```

## 分層

```
            ┌───────────────────────── ui/ ─────────────────────────┐
            │  MainWindow ── LadderView/LadderModel ── dialogs       │
            └──────▲──────────────────────────────┬─────────────────┘
       quotes_updated / status_changed            │ place_* / cancel / sync
            ┌──────┴───────── market/ ──────┐      ▼
            │ MarketDataSource              │   ┌──── trading/ ────┐
            │  ├ SimulatedSource → Simulated│   │ TradingEngine    │──events──▶ storage/ (Storage.flush)
            │  └ ShioajiSource  → QuoteBook │   │   └ Account      │
            └───────────────────────────────┘   └────────▲─────────┘
                                                         │
                                         core/ (models, calendar, contracts)
```

回放視窗（`ui/replay_window.py`）是另一條獨立的線：`HistoryStore`（`history.db`）→ `ReplayFeed`（游標、K 棒合併）
→ `CandleChart`；練習時另建一個 `ReplayEngine`（`TradingEngine` 的子類別）與自己的 `Storage` 檔案，
不碰主視窗的引擎與帳戶。詳見 [回放](09-replay.md)。

- `core/` 與 `trading/` **完全不依賴 Qt**，可以直接單元測試。
- 行情來源只透過 `MarketDataSource` 的兩個訊號與其他部分溝通。
- 介面不直接修改帳戶或委託，一律呼叫 `TradingEngine`。
- 儲存層以「引擎事件監聽者」的方式接上，引擎本身不知道資料庫存在。

## 資料流

### 報價進來

1. 行情來源發出 `quotes_updated(list[Quote])`（一定在 Qt 主執行緒）。
2. `MainWindow._on_quotes` 對每個 `Quote` 呼叫 `engine.update_quote(q)`：
   1. `sync()`：處理收盤失效與到期結算；
   2. 更新 `engine.quotes[product]`；
   3. `_match()`：檢查觸價單觸發與限價單成交；
   4. `_check_risk()`：追繳與強制平倉。

   若 `engine.is_open()`，同時交給 `ctx.bars`（`BarRecorder`）記錄 1 分 K。
3. 引擎每個狀態變化都會 `_emit(Event)`：
   - `Storage.flush()` 把變更寫入 SQLite；
   - `MainWindow._on_event` 顯示狀態列訊息並標記畫面需要重繪。
4. 100 毫秒計時器 `_refresh()` 在需要時重繪報價區與各欄位。

### 使用者下單

1. `LadderView.mousePressEvent` 依座標換算出（價格、欄位、滑鼠鍵），發出 `cell_pressed`。
2. `MainWindow._on_cell` 依欄位呼叫 `engine.place_mit / place_limit / cancel`。
3. 之後同上：事件 → 寫入資料庫 → 狀態列 → 立刻重繪。

## 計時器

全部在 `MainWindow` 中，都跑在 Qt 主執行緒：

| 計時器 | 週期 | 工作 |
|---|---|---|
| 重繪 | 100 ms | `_dirty` 為真時才更新報價區與所有欄位（約 10 Hz 上限） |
| 例行 | 1 s | `engine.sync()`（沒有報價也要處理收盤與結算）、`source.check_roll()`（換交易日）、盤別與時鐘、近月代碼 |
| 存檔 | 10 s | 儲存模擬行情狀態與 1 分 K（`ctx.save_bars()`） |

模擬行情自己另有一個 0.1–0.5 秒隨機間隔的單次計時器；Shioaji 行情有一個 100 ms 的佇列消化計時器。

## 執行緒

Shioaji 與 CSV 匯入會用到其他執行緒：

| 執行緒 | 做什麼 | 規則 |
|---|---|---|
| Qt 主執行緒 | 其他所有事情 | 引擎、帳戶、資料庫都只在這裡被存取 |
| `shioaji-connect` | 登入、查合約、快照、訂閱 | 結果只放進 `queue.Queue` |
| Shioaji 回呼執行緒 | Tick / BidAsk / 斷線回呼 | **只做 `queue.put`** |
| 拆除執行緒 | 取消訂閱、登出 | 不碰共享狀態 |
| `ImportWorker`（`QThread`） | 匯入 CSV 到 `history.db` | 自己開一個資料庫連線（WAL 模式，視窗可同時讀取）；結果以訊號送回主執行緒 |

佇列由主執行緒的計時器消化，因此引擎與帳戶資料庫永遠是單執行緒存取，不需要鎖。

## 啟動流程

`main.py` → `build_context(base_dir)`：

1. 開啟 `data/simtrade.db`（`Storage`），讀取 `AppSettings` 與商品規格（預設值＋已儲存的修改）。
2. 讀取 `data/holidays.json` 建立 `TradingCalendar`。
3. 有歷史資料時：建立空的 `Account`，由 `Storage.restore()` 載入委託、成交、平倉、資金異動、部位；
   沒有歷史資料時：以起始資金建立 `Account`（記錄一筆「初始」資金異動）。
4. 建立 `TradingEngine`，`Storage.attach(engine)` 註冊即時寫入。
5. 以儲存的狀態建立 `SimulatedMarket`。
6. 開啟 `data/history.db`（`HistoryStore`，回放用；舊版的盤別表會在這裡重建一次）。
7. `AppContext.make_source()` 依設定建立 `SimulatedSource` 或 `ShioajiSource`
   （選 Shioaji 卻沒有金鑰時，退回模擬行情並設定 `startup_warning`）。

接著 `MainWindow(ctx)`：建立介面與選單、接上訊號、啟動計時器、`_install_source()` 啟動行情、
設定視窗大小。

關閉視窗時先關閉回放視窗（結束進行中的練習），再 `AppContext.shutdown()`：停止行情（Shioaji 等待最多 5 秒登出）、
儲存模擬行情狀態、結束形成中的 1 分 K（標記為不完整）並儲存、儲存偏好、關閉兩個資料庫。

## `AppContext`

把所有長生命週期物件集中在一起，傳給介面使用：

| 欄位 | 說明 |
|---|---|
| `base_dir` | 程式資料夾 |
| `storage` | `Storage` |
| `settings` | `AppSettings` |
| `specs` | `dict[str, ContractSpec]`：**引擎與帳戶共用同一個 dict**，設定視窗就地替換其中的值 |
| `calendar` | `TradingCalendar` |
| `engine` | `TradingEngine` |
| `market` | `SimulatedMarket`（即使使用 Shioaji 也存在） |
| `source` | 目前的 `MarketDataSource` |
| `clock` | 取得目前時間的函式（測試時可注入） |
| `bars` | `BarRecorder`：從報價記錄 1 分 K |
| `history` | `HistoryStore`：回放用的 `history.db` |
| `startup_warning` | 建立行情來源時的警告文字 |
| `shioaji_module` | 測試注入的假 `shioaji` 模組 |

| 方法 | 說明 |
|---|---|
| `make_source()` | 依 `settings.data_source` 建立新的行情來源 |
| `save_settings()` | 儲存 `AppSettings` |
| `save_bars()` | 把 `bars.take_flagged()` 寫入資料庫（含仍在形成中的 K 棒）；行情來源是 Shioaji 時另外複製到 `history.db` |
| `report_dir()` | 報表資料夾 |
| `shutdown()` | 關閉程式時的清理 |

## 時間

- 所有時間都是**不帶時區的本地時間**，視為台北時間。
- 引擎、帳戶、行情都透過注入的 `clock()` 取得時間，因此測試可以固定或快轉時間。
