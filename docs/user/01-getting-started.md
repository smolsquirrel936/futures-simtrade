# 1. 安裝與啟動

## 系統需求

- Windows 10 / 11
- Python 3.12 以上（開發時使用 3.13）
- 若要使用 Shioaji 即時行情：永豐證券帳戶與 Shioaji API 金鑰

## 第一次安裝

在專案資料夾開啟終端機，建立虛擬環境並安裝套件：

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

`requirements.txt` 包含：

| 套件 | 用途 |
|---|---|
| PyQt6 | 視窗介面 |
| Jinja2 | 產生 HTML 報表 |
| shioaji 1.7.7 | 永豐即時行情（只在選用 Shioaji 行情時使用） |
| keyring | 把 Shioaji 金鑰存進 Windows 認證管理員 |
| pytest | 執行測試 |

## 啟動

任選一種：

- 在檔案總管雙擊 **`run.bat`**（不會出現命令列視窗）
- 在終端機執行 `.venv\Scripts\python main.py`

視窗預設寬 560、高約 1700 實體像素（在 150% 縮放的螢幕上是 1134 邏輯像素），
並開在螢幕最上方。若螢幕可用高度不足，會自動縮到螢幕放得下的高度。

## 第一次啟動時會發生什麼

- 建立 `data\simtrade.db`（交易紀錄）與 `data\history.db`（回放用的歷史 K 線，一開始是空的）。
- 帳戶以 **NT$100,000** 起始資金開戶（可在 設定 → 一般 修改「起始資金」，但只在首次啟動與帳戶重置時使用；回放練習另有自己的起始資金，見 [回放](10-replay.md)）。
- 模擬行情從 **38,000** 開始（設定 → 一般 →「初始價格」）。
- 預設商品是微型臺指（TMF），口數 1，自動置中開啟。

## 檔案放在哪裡

| 位置 | 內容 |
|---|---|
| `data\simtrade.db` | 所有委託、成交、部位、資金異動、設定、模擬行情狀態、交易時段記錄的 1 分 K |
| `data\history.db` | 回放用的歷史 1 分 K（匯入的 CSV、Shioaji 即時記錄），見 [回放](10-replay.md) |
| `data\replay_runs\` | 每次回放練習的委託與成交，一次一個檔案 |
| `data\holidays.json` | （選用）休市日清單 |
| `reports\` | 產生的 HTML 報表（可在報表視窗改資料夾） |
| Windows 認證管理員 | Shioaji API Key 與 Secret Key（服務名稱 `SimulationTrading.Shioaji`） |

所有變更都會**立即寫入**資料庫，程式當掉或直接關閉也不會遺失交易紀錄。

## 設定休市日

在 `data\holidays.json` 放入日期清單（JSON 陣列，`YYYY-MM-DD` 格式）：

```json
["2027-01-01", "2027-02-05", "2027-02-08"]
```

休市日沒有日盤，也不會有歸屬於該日的夜盤。檔案不存在時視為沒有休市日（只排除週六、週日）。
修改後需重新啟動程式。

## 重新開始

| 想要 | 做法 |
|---|---|
| 清空部位、委託與交易紀錄，重新開始（保留設定與 K 線） | 帳戶 → 帳戶重置 |
| 完全從頭開始（含所有歷史與設定） | 關閉程式，刪除 `data\simtrade.db` |
| 清除回放用的歷史資料 | 關閉程式，刪除 `data\history.db`（以及同名的 `-wal`、`-shm` 檔） |
| 刪除回放練習紀錄 | 刪除 `data\replay_runs\` 裡的檔案 |
| 移除 Shioaji 金鑰 | 設定 → 行情來源 → 清除已儲存的金鑰 |

刪除資料庫不會刪除 Windows 認證管理員中的 Shioaji 金鑰。

## 關閉程式

直接關閉視窗即可。關閉時會：停止行情、儲存模擬行情的價格狀態、儲存偏好設定、
登出 Shioaji（若有連線）。
