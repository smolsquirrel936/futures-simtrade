# 期貨模擬交易

以「閃電下單」報價階梯模擬交易臺股期貨、小型臺指、微型臺指的 Windows 桌面程式。
支援觸價單、限價單、市價單、HTML 交易報表，以及模擬行情或永豐 Shioaji 即時行情。
另有 K 線回放視窗：匯入歷史 1 分 K，在不看到未來 K 棒的情況下練習下單，並重播檢討過去的交易。
所有委託都只在本機模擬成交。

## 快速開始

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
run.bat
```

## 文件

完整的使用者指南與開發者文件在 **[docs/](docs/README.md)**。

## 測試

```
.venv\Scripts\python -m pytest -q
```
