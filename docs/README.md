# 期貨模擬交易 — 文件

單人使用的 Windows 桌面程式，用「閃電下單」報價階梯模擬交易臺灣期貨交易所的指數期貨：
臺股期貨（TX）、小型臺指（MTX）、微型臺指（TMF）。支援觸價單（MIT）、限價單、市價單，
並可產生 HTML 交易報表。行情可使用內建的模擬行情，或永豐 Shioaji 的即時行情。

所有委託都只在本機模擬成交，**不會送出任何真實委託**。

## 使用者指南

| 章節 | 內容 |
|---|---|
| [1. 安裝與啟動](user/01-getting-started.md) | 安裝、啟動、資料存放位置、重新開始 |
| [2. 畫面導覽](user/02-screen-layout.md) | 主視窗各區塊、報價階梯的顏色、選單、狀態列 |
| [3. 下單與刪單](user/03-placing-orders.md) | 滑鼠操作、觸價單、限價單、市價單、報價區捲動與自動置中 |
| [4. 交易規則](user/04-trading-rules.md) | 交易時段、商品規格、撮合規則、手續費與期交稅、到期結算 |
| [5. 帳戶、保證金與風險](user/05-account-and-risk.md) | 權益數、保證金、風險指標、追繳、強制平倉、入出金 |
| [6. 行情來源](user/06-market-data.md) | 模擬行情、手動控制行情、Shioaji 即時行情設定 |
| [7. 交易報表](user/07-reports.md) | 產生報表、各區塊內容、指標定義 |
| [8. 設定](user/08-settings.md) | 商品規格、一般設定、行情來源 |
| [9. 常見問題與訊息一覽](user/09-faq.md) | 被拒絕的原因、損益疑問、所有狀態列訊息 |
| [10. 回放](user/10-replay.md) | 歷史資料匯入、K 線回放、練習下單、檢討、回放設定 |

## 開發者文件

| 章節 | 內容 |
|---|---|
| [1. 架構總覽](dev/01-architecture.md) | 模組、資料流、執行緒、啟動流程 |
| [2. 交易引擎](dev/02-trading-engine.md) | `TradingEngine` 與 `Account` 的規則與 API |
| [3. 行情來源](dev/03-market-data-sources.md) | `MarketDataSource` 介面、模擬行情、Shioaji 實作、如何新增行情來源 |
| [4. 資料儲存](dev/04-storage.md) | SQLite 結構、即時寫入、還原、金鑰儲存 |
| [5. 介面實作](dev/05-ui.md) | 報價階梯模型、自動置中、邊緣捲動、更新節流 |
| [6. 報表實作](dev/06-reports.md) | 指標計算與 HTML 樣板 |
| [7. 測試](dev/07-testing.md) | 執行測試、測試結構、假的 Shioaji、離屏 UI 測試 |
| [8. 設計決策紀錄](dev/08-decisions.md) | 每項規則為什麼這樣設計、變更歷史 |
| [9. 回放](dev/09-replay.md) | 歷史資料庫、CSV 匯入、K 線合併與游標、K 線圖、檢討、回放撮合規則 |

## 快速開始

```
run.bat
```

第一次在新電腦上使用，請先看 [安裝與啟動](user/01-getting-started.md)。
