# 6. 報表實作

使用者層面的說明見 [使用者指南 → 交易報表](../user/07-reports.md)。

## 模組（`report/builder.py`）

| 名稱 | 說明 |
|---|---|
| `ReportInput` | 報表的輸入：`orders`、`fills`、`closed_trades`、`cash_flows`、`specs`、`bars`（1 分 K，可省略） |
| `INTERVALS` / `DEFAULT_INTERVAL` | 報表 K 線圖可切換的週期 `(1, 5, 15, 60)` / 預設 5 分 |
| `bucket(t, interval)` | `t` 所屬的 N 分鐘區間起點（N 須整除 60） |
| `kline_data(product, bars, fills, trades, interval)` | 單一商品的 K 線圖資料；沒有 K 線也沒有成交時回傳 `None`。`build_report()` 只為期間內有成交的商品呼叫 |
| `summarize(trades, fills)` | 一組平倉與成交的指標，回傳 dict |
| `daily_rows(trades, fills)` | 每個交易日的夜盤 / 日盤 / 合計 |
| `equity_svg(trades)` | 累計損益曲線的 SVG 字串；沒有平倉時為空字串 |
| `build_report(data, start, end, generated)` | 篩選期間、計算、套用樣板，回傳 HTML 字串；一律包含所有商品 |
| `write_report(html, folder, start, end)` | 寫成 `報表_起始_結束.html`，回傳路徑 |

委託、成交、平倉、資金異動直接使用記憶體中的引擎與帳戶資料。
K 線則由 `ReportDialog` 先 `ctx.save_bars()`（包含形成中的 K 棒），再以 `Storage.load_bars()` 讀取期間內的資料。

## 篩選

| 資料 | 期間依據 |
|---|---|
| 平倉、成交、委託 | `trading_day` 在 `[start, end]` 內 |
| 資金異動 | `time.date()` 在 `[start, end]` 內（資金異動沒有交易日） |

報表一律包含所有商品（產生報表對話框沒有商品與 K 線週期選項）。平倉依 `(close_time, id)` 排序，成交與委託依 `(time, id)` 排序。

## 指標（`summarize`）

| 鍵 | 計算 |
|---|---|
| `trades` | 平倉筆數 |
| `contracts` | 成交口數合計 |
| `gross` / `commission` / `tax` / `net` | 平倉的合計 |
| `wins` / `losses` | `net > 0` / `net < 0` 的筆數（`net == 0` 兩邊都不算） |
| `win_rate` | `wins / trades`；沒有平倉時 `None` |
| `avg_win` / `avg_loss` | 平均；沒有時 `None` |
| `profit_factor` | `Σ 獲利 / −Σ 虧損`；沒有虧損時 `None` |
| `largest_win` / `largest_loss` | 最大值 / 最小值；沒有時 `None` |
| `max_drawdown` | 依平倉順序累加 `net`，取「歷史最高點 − 目前值」的最大值；起點為 0 |

`None` 在樣板中顯示為「—」。

## 每日損益（`daily_rows`）

- 交易日取平倉與成交出現過的所有交易日，由舊到新。
- 每個交易日依 `SESSIONS = (NIGHT, DAY)` 的順序列出盤別（交易日從前一晚的夜盤開始），
  **該盤沒有平倉也沒有成交時省略**。
- 每個交易日另有 `total`。

## 曲線（`equity_svg`）

- 預設 960 × 260 的 `viewBox`，寬度隨容器縮放。
- 數列從 0 開始，每筆平倉加上 `net`。
- 三條水平格線（最高、中間、最低）附金額，0 的位置畫虛線。
- 線條顏色：最終累計 ≥ 0 用 `var(--profit)`，否則 `var(--loss)`。

## K 線與買賣點

### 資料（`kline_data`）

1. 把該商品的 1 分 K 依 `bucket(start, interval)` 合併：開＝第一根開、高＝最高、低＝最低、收＝最後一根收、量＝合計。
2. **時段（slot）＝K 棒區間與成交區間的聯集**，依時間排序。因此：
   - 休市時間不佔空間；
   - 沒有 K 線的成交也有自己的時段（K 線欄位為 `null`），買賣點仍畫得出來。
3. 每個時段：`["MM-DD HH:MM", 交易日, 盤別, 開, 高, 低, 收, 量]`（陣列以縮小檔案）。
4. 每筆成交一個 mark：

| 鍵 | 內容 |
|---|---|
| `i` | 所在時段索引 |
| `b` | 是否為買進 |
| `open` | 只有新倉（`close_qty == 0`）時為真，畫實心 |
| `p`、`q`、`t` | 價格、口數、成交時間 |
| `oc` | 「新」「平」或「平 1／新 2」 |
| `pnl` | 有平倉時為該筆成交產生的平倉淨損益合計，否則 `null` |
| `tag` | 「結算」「強平」或空字串 |

資料以 `_json_for_script()` 序列化（把 `<` 轉成 `\u003c`，避免資料中的 `</script>` 提前結束區塊），放在 `<script type="application/json">` 中。
每個商品嵌入 `{"default": 5, "charts": {週期: kline_data(...)}}`，`INTERVALS` 的每個週期各一份，因此報表不需要程式就能切換週期（檔案較大，主要是 1 分 K 那份）。

### 繪圖（樣板內的 JavaScript）

不使用外部函式庫，直接畫在 `<canvas>`：

- 圖表標題右側的按鈕（`.seg button[data-iv]`）切換週期：換成該週期的資料，顯示範圍回到最後 240 個時段。
- 顯示範圍為 `[from, to)` 個時段；初始為最後 240 個。
- 滾輪：以滑鼠所在時段為錨點縮放（×1.25 / ×0.8），最少 10 個時段。拖曳：平移。雙擊：全部。
- 價格軸依可見範圍內的 K 棒高低與成交價自動調整，上下留 15%；格線間距取 1 / 2 / 5 × 10ⁿ。
- 交易日或盤別改變處畫虛線並標示「MM/DD 盤別」；畫面起點在盤中時，左上角也標示。
- 時間標籤間隔至少 70 px。
- K 棒寬度為時段寬的 70%（最多 14 px）。
- 買進 ▲ 畫在 K 棒低點下方，賣出 ▼ 畫在高點上方；沒有 K 棒時以成交價為基準。同一時段多筆時往外堆疊。
- 顏色讀取頁面的 CSS 變數（`--profit`、`--loss`、`--line`、`--muted`、`--panel`），因此跟著深色模式變化。
- 依 `devicePixelRatio` 設定 canvas 解析度，高解析度螢幕不會模糊。
- 滑鼠停留：十字線與提示框（時段、開高低收量、該時段每筆成交）。

## 樣板（`report/template.html.j2`）

- Jinja2，`autoescape` 開啟；SVG 以 `|safe` 插入（內容全由程式產生）。
- 篩選器：`money`（千分位，`None` → 「—」）、`pct`、`ratio`、`pnl`（回傳 CSS class `profit` / `loss`）、`direction`（多單 / 空單）。
- 全部 CSS 與 JS 內嵌，不使用外部資源。
- 以 CSS 變數定義顏色，並以 `prefers-color-scheme: dark` 提供深色配色。
- 表格排序：`table.sortable` 的每個標題可點擊。數值欄優先使用 `data-v` 屬性；
  沒有時，若文字是數字就以數字排序，否則以 `localeCompare(..., "zh-Hant")` 排序。

## 修改報表

- **新增指標**：在 `summarize()` 加鍵，在樣板的「總覽」與「商品別」加欄位，並在 `tests/test_report.py` 加測試。
- **新增區塊**：在 `build_report()` 準備資料、傳入樣板，並在樣板右側目錄（`aside.toc`）加連結；目錄依各區塊的 `id` 標示目前閱讀的區塊。
- 樣板的變數都由 `build_report()` 的 `render(...)` 傳入，查看那裡即可知道可用的資料。
