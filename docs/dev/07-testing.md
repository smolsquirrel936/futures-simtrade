# 7. 測試

## 執行

```
.venv\Scripts\python -m pytest -q
```

目前共 228 個測試（含參數化），約 4 秒完成。不需要網路、不需要 Shioaji 金鑰，也不會開啟視窗。

只跑一個檔案或一個測試：

```
.venv\Scripts\python -m pytest tests/test_engine.py -q
.venv\Scripts\python -m pytest -q -k mit
```

`pyproject.toml` 設定了 `pythonpath = ["."]` 與 `testpaths = ["tests"]`。

## 測試檔案

| 檔案 | 數量 | 涵蓋 |
|---|---|---|
| `test_calendar_contracts.py` | 22 | 交易時段邊界、夜盤歸屬、休市日、合約代碼、結算日、換月、漲跌停、期交稅、規格驗證 |
| `test_account.py` | 4 | 損益與費用、先進先出與反手、空單權益數、帳戶重置清除紀錄 |
| `test_engine.py` | 24 | 時段限制、市價與限價成交、刪單、觸價單規則與觸發、跳空觸發、觸發失敗、收盤失效、保證金、追繳、強制平倉、到期結算、帳戶重置、重置後今日損益歸零 |
| `test_simulated.py` | 5 | 隨機漫步不超出漲跌停、五檔合理、三商品同價、手動移動、換日參考價 |
| `test_storage.py` | 5 | 完整存取與還原、換盤後還原的委託失效、重置後部位、重置刪除已儲存紀錄、設定與行情狀態 |
| `test_report.py` | 7 | 指標、空資料、每日夜盤 / 日盤、曲線、完整報表、商品與期間篩選、K 線只畫有成交的商品 |
| `test_shioaji.py` | 11 | 代碼對應、`QuoteBook`、試撮略過、合約解析備援、連線、回呼與佇列、斷線、登出、登入失敗、缺少商品、金鑰 |
| `test_bars.py` | 9 | 1 分 K 記錄（開高低收、量、夜盤歸屬、重設）、存取與覆蓋、區間合併、K 線圖資料與買賣點、只有成交沒有 K 線、JSON 安全、報表區塊與週期切換 |
| `test_replay.py` | 43 | 多小時 K 不跨盤、多日 K 依交易日號碼分組（與載入起點無關）、沒有號碼時的分組、多日 K 的「+1根」、盤別彙總與舊資料表重建、盤別判斷、依日盤／夜盤找起點與隨機起點、K 棒以開盤時間切分、日 K 的夜盤歸屬、均線（含形成中的 K 棒）、換月標記、游標起點與單步、預先載入之後的盤別、練習禁止倒退、切換週期、載入更早的資料 |
| `test_history.py` | 13 | CSV 欄位檢查、換月只往前、略過的資料與計數、匯入與重複匯入、取消、即時 K 棒不覆蓋 CSV、跨午夜的夜盤、不完整分鐘的標記、只複製 Shioaji 的 K 棒 |
| `test_replay_ui.py` | 19 | 預設縮放、捲軸與圖同步（含新 K 棒與滾輪）、捲軸最左邊載入更早資料、沒有資料、起點、改用下一個同種盤別並跳出說明、夜盤起點、隨機起點依所選盤別、選單與日期欄寬度、各週期繪製、練習模式限制、隨機起點隱藏日期、播放與速度、資料結束、拖曳捲動與新 K 棒、載入更早資料、背景匯入、主視窗開啟回放 |
| `test_replay_engine.py` | 14 | 回放撮合：區間內以委託價成交、超出整根以收盤價、等待後成交、開盤跳空、市價與觸價以收盤價、三商品同價、盤別失效、資料月份與換月結算、漲跌停、`end_time` |
| `test_review.py` | 8 | 檢討時間點的部位與委託線、拒絕與市價單不畫線、事件時間與商品篩選、帳戶重置、舊資料庫補上 `end_time`、主視窗 K 線當回放來源、`day_context`、`seek` |
| `test_replay_trading_ui.py` | 14 | 週期的兩個下拉選單、預設速度 2 秒／根、練習起始資金設定（記住、用於新練習、設定視窗）、下單面板與高低區間、區間內成交與圖上標記、等待的委託隨 K 棒成交、起點前不能下單、結束練習儲存紀錄、沒下單不儲存、開始新回放結束上一次、隱藏日期時遮住合約月份、檢討練習紀錄（上一筆／下一筆）、沒有紀錄、檢討主視窗帳戶 |
| `test_time_axis.py` | 13 | 長週期改標日期、30 日 K 標年份、1 分 K 每 15 分鐘、捲動時標籤位置與文字不變、縮小時改用較大的倍數、長週期 K 棒內插、換日與換盤顯示日期、隱藏日期、重疊時捨棄的結果與起點無關、形成中的 K 棒不標未來時間、日 K 標月份與週一、記住上次匯入路徑 |
| `test_ui.py` | 20 | 固定列與置中、自動置中、捲動、邊緣捲動與 hold、滑鼠停留外框、視窗大小、下單與刪單、手動行情觸發觸價單、休市、只在交易時段記錄 K 線、切換商品、切換到 Shioaji 再切回 |

## 測試工具（`tests/conftest.py`）

| 名稱 | 說明 |
|---|---|
| `OPEN_TIME` | 2026-11-26（週四）10:00，日盤交易中，近月為 2026 年 12 月 |
| `FakeClock` | 可呼叫的時鐘，修改 `.now` 即可快轉 |
| `make_quote(product, last, bid, ask, reference)` | 產生五檔報價；預設 `bid = last`、`ask = last + 1` |
| `make_engine(balance, now, holidays)` | 建立引擎與帳戶 |
| `engine` fixture | `make_engine()` |
| `MemoryKeyring` | 記憶體中的 keyring 後端 |
| `isolated_credentials`（autouse） | 每個測試都換成 `MemoryKeyring`，並清除 `SHIOAJI_API_KEY` / `SHIOAJI_SECRET_KEY` 環境變數 |

**任何測試都不會讀寫真實的 Windows 認證管理員**，也不會讀到環境中的真實金鑰。

## 假的 Shioaji（`tests/test_shioaji.py`）

`FAKE_SJ` 是一個模擬 `shioaji` 模組的物件，`FakeApi` 模擬 `sj.Shioaji`：

- 記錄 `simulation` 參數、`login` 的參數、訂閱、取消訂閱、登出；
- `Contracts.Futures.<root>` 為 dict，內含 `<root>R1` 合約；
- `snapshots()` 回傳固定快照；
- 回呼裝飾器把函式存成 `tick_cb`、`bidask_cb`、`down_cb`，測試直接呼叫它們模擬推播；
- 類別屬性 `fail_login`、`roots` 控制登入失敗與缺少商品。

`ShioajiSource(..., sj=FAKE_SJ)` 注入；測試以 `src._thread.join()` 等待連線，再手動呼叫 `src.drain()`。
`AppContext.shioaji_module` 讓整個程式使用假模組（`test_switch_to_shioaji_and_back`）。

## UI 測試

- 在匯入 PyQt6 前設定 `QT_QPA_PLATFORM=offscreen`。
- `window` fixture 以暫存資料夾與固定時鐘建立 `AppContext`，行情設為手動，商品為微台。
- 直接呼叫主視窗的方法（`_on_cell`、`_market`、`_cancel`、`move_price`、`_refresh`）與報價區的方法
  （`set_edge`、`edge_step(hovered_ms=...)`、`wheelEvent`、`leaveEvent`），不模擬真實滑鼠。

邊緣捲動、視窗大小、滑鼠停留外框另外在真實螢幕上以 `QTest.mouseMove` 驗證過（非自動化測試）。
注意：視窗顯示後的**第一次** `QTest.mouseMove` 只會讓滑鼠進入視窗，不會產生移動事件；
要先移動一次再開始驗證。

## 報表的 K 線圖

pytest 只驗證 K 線圖的**資料**與 HTML 結構，不執行 JavaScript。
繪圖與互動是以模擬三個交易日產生報表，再用 Edge 無頭模式截圖驗證：

```
msedge --headless=new --disable-gpu --hide-scrollbars --window-size=1200,1700 --screenshot=out.png file:///.../報表.html
```

要測試互動，可以在報表副本的 `</body>` 前加入一段 script，在 `load` 時對 canvas 送出
`WheelEvent` / `MouseEvent`，再截圖。注意：加上 `--user-data-dir` 或 `--virtual-time-budget` 時截圖沒有產生。

## 回放的測試

- `tests/test_replay.py` 的 `store` fixture 建立一個暫存的 `history.db`：2024-03-10～03-15 每天夜盤＋日盤各 30 分鐘，
  每分鐘收盤價遞增，方便預期 K 棒的開高低收。`test_replay_ui.py`、`test_replay_trading_ui.py`、`test_review.py` 共用它。
- 回放視窗的 `win` fixture 傳入暫存的 `runs_dir`、固定的 `now`（練習紀錄檔名）與 `random.Random(3)`（隨機起點）。
- 自己建立 `QApplication` 時**一定要保留參照**（`app = QApplication.instance() or QApplication([])`）：
  沒有保留時物件立刻被回收，之後建立視窗會讓 Qt 直接中止（0xC0000409），單獨執行該測試時才會發生。
- 不要用 `QTimer.singleShot(0, 某物件的方法)` 延後呼叫可能被刪除的物件；測試會先刪除視窗，計時器觸發時就會當掉
  （見 [設計決策紀錄](08-decisions.md) 的「回放檢討與練習下單」）。
- 會開啟對話框的路徑（匯入結果）使用非模態的 `open()`，測試不會卡住。

離屏模式沒有字型，截圖的文字都是方框。要檢查畫面，用一般平台建立視窗並設定
`WA_DontShowOnScreen` 後 `show()`，再 `grab()`：不會出現在螢幕上，但文字正常。

## 撰寫新測試的建議

- **規則類**（引擎、帳戶、日曆）：用 `make_engine()` 與 `make_quote()`，以 `engine.clock.now = ...` 控制時間。
- **需要 Qt 的**：參考 `test_ui.py` 的 `qapp` 與 `window` fixture；回放參考 `test_replay_ui.py` 的 `win`。
- **行情來源**：參考 `FakeApi`，讓外部服務可以被替換。
- 保證金相關測試注意起始資金：預設 100,000 只夠 2 口微台，掛單也會佔用保證金。
