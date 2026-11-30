# 2. 交易引擎

本章說明 `simtrade/core/` 與 `simtrade/trading/`。這兩層都不依賴 Qt。
使用者看到的規則請見 [使用者指南 → 交易規則](../user/04-trading-rules.md)。

## 資料型別（`core/models.py`）

### 列舉

| 列舉 | 值 |
|---|---|
| `Side` | `BUY`（買）、`SELL`（賣）；`.sign` 為 +1 / −1，`.opposite` 為反方向 |
| `OrderType` | `MARKET`（市價）、`LIMIT`（限價）、`MIT`（觸價） |
| `OrderStatus` | `WORKING` 委託中、`PENDING` 等待觸價、`FILLED` 全部成交、`TRIGGERED` 已觸發、`TRIGGER_FAILED` 觸發失敗、`CANCELLED` 已刪單、`SESSION_CANCELLED` 收盤取消、`EXPIRED` 到期、`REJECTED` 已拒絕 |
| `Session` | `DAY` 日盤、`NIGHT` 夜盤 |
| `FillTag` | `NORMAL` 一般、`SETTLEMENT` 結算、`FORCED` 強平 |

`ACTIVE_STATUSES = {WORKING, PENDING}`：只有這兩種狀態的委託會被撮合、會顯示在報價區。

### 資料類別

| 類別 | 重點欄位 |
|---|---|
| `Order` | `id`、`product`、`contract_code`、`side`、`type`、`qty`、`time`、`trading_day`、`session`、`price`（限價）、`trigger_price`（觸價）、`trigger_rising`（觸價方向：`True` 等上漲、`False` 等下跌；舊資料為 `None`，視為買進等下跌、賣出等上漲）、`status`、`filled_qty`、`parent_id`（觸價單觸發出的市價或限價單指回觸價單）、`reason`、`end_time`（成交、刪單、失效、拒絕、觸發的時間；回放檢討用） |
| `Fill` | `order_id`、`price`、`qty`、`open_qty`、`close_qty`、`commission`、`tax`、`tag`、交易日與盤別 |
| `Lot` | 一筆未平倉部位：`side`、`qty`、`price`、`open_fill_id`、`open_commission`、`open_tax`（每口） |
| `ClosedTrade` | 一筆平倉：開平倉時間與價格、`points`、`gross`、`commission`、`tax`、`net`、平倉的交易日 / 盤別 / `tag` |
| `CashFlow` | `kind`（初始 / 入金 / 出金 / 重置）、`amount`、`balance_after` |
| `Quote` | `product`、`last`、`reference`、`volume`、`bids`、`asks`（`(價格, 數量)`，最佳在前）、`time`；`best_bid` / `best_ask` 屬性 |

價格一律是**整數點數**，金額一律是**整數新台幣**。

## 交易日曆（`core/calendar.py`）

| 常數 | 值 |
|---|---|
| `DAY_OPEN` / `DAY_CLOSE` | 08:45 / 13:45 |
| `NIGHT_OPEN` / `NIGHT_CLOSE` | 15:00 / 05:00 |

`TradingCalendar(holidays)`：

| 方法 | 說明 |
|---|---|
| `from_json(path)` | 讀取 `["YYYY-MM-DD", ...]`；檔案不存在時沒有休市日 |
| `is_business_day(d)` | 週一至週五且不在休市日 |
| `next_business_day(d)` | `d` 之後的下一個營業日 |
| `classify(dt)` | 回傳 `SessionKey(trading_day, session)`。即使在休市時間也會回傳「剛結束或即將開始」的那一盤 |
| `is_open(dt)` | 是否在交易時段內 |

`classify` 規則：

| 時間 | 盤別 | 交易日 |
|---|---|---|
| ≥ 15:00 | 夜盤 | `next_business_day(當天)` |
| < 05:00 | 夜盤 | `next_business_day(前一天)` |
| 其他 | 日盤 | 當天（非營業日則為下一個營業日） |

`is_open` 規則：夜盤要求「開盤那一天」是營業日；日盤要求當天是營業日且在 08:45–13:45。

## 商品規格（`core/contracts.py`）

`ContractSpec`（frozen dataclass）：`product`、`name`、`label`、`code_prefix`、`multiplier`、
`original_margin`、`maintenance_margin`、`commission`、`tax_rate`（`Decimal`，預設 0.00002）、`tick`。

| 方法 / 函式 | 說明 |
|---|---|
| `spec.tax(price)` | 每口期交稅，`Decimal` 計算後 `ROUND_HALF_UP` 到元 |
| `spec.validate()` | 金額必須是正整數、維持 ≤ 原始、稅率 ≥ 0，否則 `ValueError` |
| `DEFAULT_SPECS` / `PRODUCTS` | 預設規格；`("TX", "MTX", "TMF")` |
| `third_wednesday(y, m)` | 第三個星期三 |
| `settlement_date(y, m, cal)` | 第三個星期三，遇休市順延 |
| `near_month(now, cal)` | `now` ≥ 當月結算日 13:30 時為下個月，否則為當月 |
| `contract_code(spec, y, m)` / `near_contract_code(spec, now, cal)` | 例如 `TMFL6` |
| `display_name(spec, now, cal)` | 例如 `微台指12` |
| `price_limits(ref)` | `(ref*11//10, ceil(ref*9/10))`，全部以整數運算 |

## 帳戶（`trading/account.py`）

`Account` 只管錢與部位，不知道委託或時段。

| 屬性 | 說明 |
|---|---|
| `cash` | 帳戶餘額 |
| `lots[product]` | 先進先出的 `Lot` 清單；同一商品的部位永遠同方向 |
| `fills` / `closed_trades` / `cash_flows` | 只增不減的歷史紀錄 |

| 方法 | 說明 |
|---|---|
| `position(p)` | 帶正負號的淨口數 |
| `avg_price(p)` | 部位均價 |
| `unrealized(p, last)` / `equity(lasts)` | 未平倉損益 / 權益數 |
| `position_margin(maintenance=False)` | 部位的原始 / 維持保證金合計 |
| `realized(trading_day)` | 該交易日的平倉淨損益 |
| `apply_fill(...)` | 自動開平倉，回傳 `(Fill, list[ClosedTrade])` |
| `deposit` / `withdraw` / `reset` | 資金異動；`reset` 直接清空部位 |
| `restore(fills, trades, flows, lots)` | 從資料庫載入 |

### `apply_fill` 的計算

1. 本次成交每口手續費 `c = spec.commission`、期交稅 `t = spec.tax(price)`。
2. 從最舊的反向 `Lot` 開始配對，每段 `q` 口產生一筆 `ClosedTrade`：
   - `points = (平倉價 − 開倉價) × lot.side.sign`
   - `gross = points × multiplier × q`，**加入** `cash`
   - `commission = q × (lot.open_commission + c)`、`tax = q × (lot.open_tax + t)`
   - `net = gross − commission − tax`
3. 剩餘口數建立新的 `Lot`，記錄開倉當下的每口手續費與稅。
4. `cash -= qty × (c + t)`（成交當下扣整筆費用）。

開倉費用存在 `Lot` 上，因此之後在設定中修改手續費，不會影響已開倉部位的平倉計算。

### 帳戶餘額不儲存

`restore()` 重新計算：

```
cash = Σ cash_flows.amount + Σ closed_trades.gross − Σ fills.(commission + tax)
```

帳戶重置會清空成交、平倉、資金異動紀錄，再記一筆金額為新餘額的「重置」資金異動，所以上式永遠成立，帳戶餘額不可能和紀錄不一致。
編號（成交、部位、平倉、資金異動、委託）在重置後繼續遞增，不會重複使用已刪除紀錄的編號。

## 引擎（`trading/engine.py`）

### 建構

```python
TradingEngine(specs, calendar, account, clock=datetime.now, ignore_session_hours=False)
```

### 公開方法

| 方法 | 回傳 | 說明 |
|---|---|---|
| `sync()` | — | 套用時間規則：收盤 / 換盤失效、到期結算。`update_quote`、`place_*`、`cancel` 都會先呼叫；介面另外每秒呼叫一次（沒有報價時也要處理收盤與結算） |
| `update_quote(q)` | — | 更新報價、撮合、檢查風險 |
| `place_market(p, side, qty)` | `Order` | |
| `place_limit(p, side, price, qty)` | `Order` | 可成交時立即成交 |
| `place_mit(p, side, trigger, qty)` | `Order` | |
| `cancel(p, side, type, price=None, reason="")` | 刪除筆數 | 指定價格時只刪該價位 |
| `cancel_all(reason)` | 刪除筆數 | 所有商品的所有委託與觸價單 |
| `deposit(amount)` / `withdraw(amount)` | `bool` | 出金上限為可用保證金 |
| `reset(balance)` | — | 刪除所有委託並重置帳戶：清空委託、成交、平倉、資金異動紀錄 |
| `restore(orders)` | — | 載入委託；過期的會在下次 `sync()` 失效 |

被拒絕的委託也會回傳 `Order`（狀態 `REJECTED`、`reason` 為原因），並記錄在 `orders` 中。

### 查詢

| 方法 | 說明 |
|---|---|
| `contract_code(p)` | 目前的近月代碼 |
| `is_open()` | 交易時段內，或開啟了忽略交易時段 |
| `active_orders(product, side, type)` | 篩選有效委託 |
| `qty_by_price(p, side, type)` | 報價區用：每個價位（觸價單用觸價）的剩餘口數 |
| `lasts()` / `equity()` | 各商品成交價 / 權益數 |
| `required_margin(extra=None)` | 所需保證金；`extra=(p, side, qty)` 用於試算新委託 |
| `available_margin()` / `risk_ratio()` | 可用保證金 / 風險指標（無部位時為 `None`） |

### 下單檢查順序

`_validate()`：口數 > 0 → 在交易時段 → 有報價 → 價格（或觸價）在漲跌停內。之後：

| 委託 | 其他檢查 |
|---|---|
| 市價 | 有對手價 → 保證金 |
| 限價 | 保證金（以掛單試算） |
| 觸價 | 觸價 ≠ 成交價，並記下方向 `trigger_rising = trigger > last`；**不檢查保證金** |

### 委託登記時機

`_new_order()` 建立的委託**不會**立刻放進 `self.orders`，
要等到 `_accept()`（掛單成功）、`_fill()`（成交）或 `_reject()`（拒絕）才登記。
這是為了讓保證金試算不會把正在檢查的這筆委託算兩次（曾經是實際發生過的錯誤，見 [設計決策紀錄](08-decisions.md)）。

### 保證金

```python
def required_margin(extra=None):
    for 每個商品:
        wb = 掛單中的買進限價剩餘口數 (+ extra 若是買進)
        ws = 掛單中的賣出限價剩餘口數 (+ extra 若是賣出)
        total += original_margin × max(|pos + wb|, |pos − ws|)

def _margin_ok(p, side, qty):
    before = required_margin()
    after = required_margin((p, side, qty))
    return after <= before or after <= equity()
```

- 觸價單不計入 `wb` / `ws`。
- 平倉委託不會讓 `after` 大於 `before`，因此永遠通過，即使已經處於保證金不足的狀態。

### 撮合（`_match`）

每次 `update_quote` 時，依委託 `id` 順序檢查該商品所有有效委託：

| 類型 | 條件（`side.sign` 統一買賣兩邊） | 動作 |
|---|---|---|
| 觸價 | `trigger_rising` 時 `last ≥ trigger`，否則 `last ≤ trigger` | `_trigger(o, last)` |
| 限價 | `(對手最佳價 − price) × sign ≤ 0` | 以 `price` 成交 |

`_trigger(mit, now_price)`：觸價單改為 `TRIGGERED`，依 `mit_limit_ticks`（來自 設定 → 觸價設定）建立 `parent_id` 指向它的委託：

| `mit_limit_ticks` | 送出 | 失敗條件 |
|---|---|---|
| `None` | 市價單，以對手最佳價成交 | 無對手價、保證金不足 |
| `N` | 限價單，價格 `now_price + N × tick × sign`（夾在漲跌停內），交給 `_work_limit()` | 保證金不足 |

失敗時觸價單改為 `TRIGGER_FAILED`、送出的委託 `REJECTED`。

`_work_limit(order)`：剛接受的限價單（`place_limit` 或觸價送出）若對手最佳價已經到達委託價，立即以**對手最佳價**成交（不是委託價），否則留著等 `_match`。

### 時間規則（`sync`）

`_expire_orders(now)`：有效委託符合以下任一條件即失效：

- 目前不在交易時段（且未開啟忽略交易時段）；
- 委託的 `(trading_day, session)` 不等於 `classify(now)`；
- 委託的 `contract_code` 不等於目前近月代碼。

限價單改為 `SESSION_CANCELLED`、觸價單改為 `EXPIRED`，原因為「收盤」或「合約到期」。
因為比對的是盤別而不是「是否剛收盤」，所以程式關閉期間換了盤，重開後也會正確失效。

`_settle_expired_contracts()`：任何 `Lot` 的合約代碼不等於目前近月時，以該商品最新成交價
（沒有報價時用開倉價）建立反向市價單並成交，`tag=SETTLEMENT`。

### 風險（`_check_risk`）

在 `update_quote`、市價成交、限價立即成交、入金後執行：

1. 沒有部位：解除追繳，結束。
2. `equity / position_margin < 0.25`：`_force_liquidate()`。
3. 否則：`equity < position_margin(maintenance=True)` 時進入追繳狀態。

`_force_liquidate()`：發出 `FORCED_LIQUIDATION` 事件 → `cancel_all("強制平倉")` →
每個有部位的商品以對手最佳價（沒有則用成交價）市價平倉，`tag=FORCED` → 解除追繳。

### 事件

`_emit(kind, message, payload)` 把 `Event` 加入 `engine.events`，並依序呼叫 `engine.listeners`。

| `EventKind` | `payload` | 何時 |
|---|---|---|
| `ORDER` | `Order` | 委託成功、拒絕、刪除、失效、觸發、觸發失敗 |
| `FILL` | `Fill` | 每筆成交 |
| `TRADE` | `ClosedTrade` | 每筆平倉 |
| `MESSAGE` | `None` | 彙總訊息，例如「已刪除 2 筆限價委託」 |
| `MARGIN_CALL` | `bool` | 進入 / 解除追繳 |
| `FORCED_LIQUIDATION` | `float`（風險指標） | 強制平倉開始 |
| `ACCOUNT` | `None` | 入金、出金、重置 |

`message` 是給狀態列的中文訊息。監聽者目前有兩個：`Storage.flush` 與 `MainWindow._on_event`。

委託離開有效狀態一律經過 `_end(order, status, reason)`，同時寫入 `end_time = clock()`。

## 回放引擎（`trading/replay_engine.py`）

`ReplayEngine(TradingEngine)` 用於回放練習，規則見 [回放](09-replay.md#第二階段回放下單)：

| 覆寫 | 內容 |
|---|---|
| `advance(bar, reference, volume)` | 回放每揭露一根 1 分 K 呼叫一次：時鐘移到 `bar.start` → `sync()`（失效、換月結算）→ 三個商品都設成同一個報價 → 以這根 K 棒撮合等待中的委託 |
| `place_limit` | 這根 K 棒的高低區間內以委託價成交；超出整根 K 棒（買高於最高、賣低於最低）以收盤價成交；另一側則等待 |
| `place_mit` | 先照一般規則檢查（方向以收盤價決定）；觸價在區間內立即觸發，`now_price` = 觸價 |
| `_work_limit` | 以目前這根 K 棒決定：區間內以委託價成交、超出整根以收盤價成交、另一側等待（`place_limit` 與觸價送出的限價單共用） |
| `_opposite_best` | 收盤價：市價單、觸價觸發、強制平倉都以收盤價成交 |
| `_match_bar` | 等待中的限價單：K 棒碰到委託價即以委託價成交，開盤價已越過時以開盤價成交；觸價單：依 `trigger_rising` 看最高或最低價，碰到即觸發，`now_price` 為觸價（開盤就越過時為開盤價） |
| `contract_code` | 來自資料的 `contract`（`YYYYMM`）；即時記錄的 K 棒沒有月份時沿用上一個已知月份，都沒有才用日曆 |
| `_settle_expired_contracts` | 換月時以**舊月份最後一根的收盤價**結算（資料比日曆早一天換月，用新月份價格結算會產生假的價差損益） |

`ignore_session_hours=True`：盤別由資料決定，委託仍然只在下單的盤別有效。
