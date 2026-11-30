"""回放視窗: replay stored 1-minute bars as candles, never showing bars after the cursor.

Modes (chosen when a run starts):
- 練習: trade on the 閃電下單 panel; going backward is blocked; a random start hides the dates
  until 結束練習 or the data ends. Each run has its own account, saved for 檢討.
- 瀏覽: free movement in both directions, no trading.
- 檢討: replay a record (the main window's account, or a saved practice run): order lines,
  fill marks and the account appear as they were at the replay time. Free movement.
"""
from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping

from PyQt6.QtCore import QDate, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QCloseEvent
from PyQt6.QtWidgets import (QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog,
                             QFormLayout, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMessageBox,
                             QProgressDialog, QPushButton, QSpinBox, QSplitter, QStackedWidget,
                             QVBoxLayout, QWidget)

from ..core.calendar import DAY_OPEN, NIGHT_OPEN
from ..core.contracts import DEFAULT_SPECS, PRODUCTS, ContractSpec
from ..core.models import Side
from ..market.replay import (DAILY, FREQ_NUMBERS, SPEEDS, HistorySource, ReplayFeed, SessionInfo,
                             is_daily, session_kind, session_open)
from ..storage.db import Storage
from ..storage.history import (ACCOUNT, CSV, AccountBars, CsvImportError, HistoryStore, ImportStats,
                               guess_product, import_csv)
from ..trading.account import Account
from ..trading.engine import TradingEngine
from ..trading.replay_engine import ReplayEngine
from ..trading.review import Records, review_at
from . import theme
from .candle_chart import CandleChart, ChartLine, ChartMark
from .replay_panels import ReviewPanel, TradePanel

PRACTICE, BROWSE, REVIEW = "practice", "browse", "review"
MAIN_RECORD = "main"
MINUTE = timedelta(minutes=1)
RUN_KEY = "replay_run"
LAST_IMPORT_KEY = "last_import_path"
PRACTICE_BALANCE_KEY = "practice_balance"  # 回放設定 → 練習起始資金 (history.db meta)
DEFAULT_SPEED = 2                          # seconds per 1-minute bar when the window opens
# Candle frequency drop-downs: unit name, minutes per unit, the numbers offered with it.
FREQ_UNITS = (("分", 1, FREQ_NUMBERS), ("時", 60, FREQ_NUMBERS), ("日", DAILY, FREQ_NUMBERS))
EXTRA_QSS = """
QPushButton:checked { background: #ffc83d; }
QPushButton:disabled { color: #8a8a8a; background: #bdbdbd; }
QDateEdit { background: white; color: black; padding: 1px 4px; font-weight: bold; }
"""


# ==== records and runs ==========================================================================

@dataclass
class MainAccount:
    """What 檢討 needs from the main window: its account and the bars it recorded."""
    conn: sqlite3.Connection        # simtrade.db
    engine: TradingEngine
    save_bars: Callable[[], None]

    def history(self) -> AccountBars:
        self.save_bars()  # include the minutes recorded since the last periodic save
        return AccountBars(self.conn)

    def records(self, product: str) -> Records:
        acct = self.engine.account
        return Records(list(self.engine.orders.values()), list(acct.fills), list(acct.cash_flows), {product})


@dataclass
class RunInfo:
    path: Path
    product: str          # the price series the run was replayed on
    start: datetime       # open of the session it started at
    created: datetime

    @property
    def label(self) -> str:
        kind = session_kind(self.start).value
        return f"練習 {self.created:%m-%d %H:%M}：{self.product} {self.start:%Y-%m-%d} {kind}起"


def list_runs(runs_dir: Path) -> list[RunInfo]:
    """Saved practice runs, newest first."""
    out = []
    for path in sorted(runs_dir.glob("*.db"), reverse=True):
        st = Storage(path)
        meta = st.get(RUN_KEY)
        st.conn.close()
        if meta:
            out.append(RunInfo(path, meta["product"], datetime.fromisoformat(meta["start"]),
                               datetime.fromisoformat(meta["created"])))
    return out


def load_run_records(path: Path) -> Records:
    from ..core.models import CashFlow, Fill, Order
    st = Storage(path)
    try:
        return Records(st.load(Order), st.load(Fill), st.load(CashFlow))
    finally:
        st.conn.close()


class PracticeRun:
    """One practice run: a fresh account on a ReplayEngine, written through to its own file."""

    def __init__(self, path: Path, specs: Mapping[str, ContractSpec], balance: int,
                 product: str, session: SessionInfo, created: datetime):
        self.path = path
        self.specs = dict(specs)
        self.engine = ReplayEngine(self.specs, Account(self.specs, balance, session.first), session.first)
        self.storage = Storage(path)
        self.storage.attach(self.engine)
        self.meta = {"product": product, "start": session.open.isoformat(),
                     "created": created.isoformat(timespec="seconds"), "balance": balance, "ended": False}
        self.storage.set(RUN_KEY, self.meta)
        self.finished = False

    def records(self) -> Records:
        acct = self.engine.account
        return Records(list(self.engine.orders.values()), list(acct.fills), list(acct.cash_flows))

    def finish(self) -> bool:
        """Cancel working orders and close the file. A run without any order is deleted.

        Returns whether the run was kept."""
        if self.finished:
            return bool(self.engine.orders)
        self.finished = True
        self.engine.cancel_all("練習結束")
        kept = bool(self.engine.orders)
        if kept:
            self.meta["ended"] = True
            self.storage.set(RUN_KEY, self.meta)
        self.storage.close()
        if not kept:
            self.path.unlink(missing_ok=True)
        return kept


# ==== CSV import ==============================================================================

class ImportWorker(QThread):
    """Runs import_csv on its own database connection."""
    progressed = pyqtSignal(float)
    done = pyqtSignal(object)    # ImportStats
    failed = pyqtSignal(str)

    def __init__(self, csv_path: str, product: str, db_path: Path):
        super().__init__()
        self.csv_path, self.product, self.db_path = csv_path, product, db_path
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        store = HistoryStore(self.db_path)
        try:
            stats = import_csv(self.csv_path, self.product, store, self.progressed.emit,
                               lambda: self._cancel)
            self.done.emit(stats)
        except CsvImportError as e:
            self.failed.emit(str(e))
        except Exception as e:  # noqa: BLE001 — shown to the user instead of killing the thread
            self.failed.emit(f"{type(e).__name__}: {e}")
        finally:
            store.close()


def import_summary(product: str, s: ImportStats) -> str:
    lines = [f"商品：{product}"]
    if s.first and s.last:
        lines.append(f"期間：{s.first:%Y-%m-%d %H:%M} ～ {s.last:%Y-%m-%d %H:%M}")
    lines.append(f"匯入：{s.imported:,} 筆")
    lines.append(f"捨棄（換月後的舊月份）：{s.dropped_roll:,} 筆")
    skipped = [(n, label) for n, label in ((s.out_of_hours, "非交易時段"), (s.invalid, "格式錯誤"),
                                           (s.unsorted, "時間未遞增或重複")) if n]
    if skipped:
        lines.append("略過：" + "；".join(f"{label} {n:,} 筆" for n, label in skipped))
    return "\n".join(lines)


# ==== 回放設定 ==================================================================================

class ReplaySettingsDialog(QDialog):
    def __init__(self, balance: int, specs: Mapping[str, ContractSpec], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("回放設定")
        form = QFormLayout(self)
        self.balance = QSpinBox(minimum=10_000, maximum=2_000_000_000, singleStep=10_000, value=balance)
        self.balance.setGroupSeparatorShown(True)
        self.balance.setSuffix(" 元")
        form.addRow("練習起始資金", self.balance)
        margins = "、".join(f"{specs[p].name} {specs[p].original_margin:,}" for p in PRODUCTS if p in specs)
        note = QLabel(f"每次開始練習時的帳戶金額，與主視窗的帳戶無關；修改後從下一次練習開始生效。\n"
                      f"每口原始保證金：{margins}。")
        note.setWordWrap(True)
        form.addRow("", note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("確定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


# ==== window =================================================================================

class ReplayWindow(QMainWindow):
    def __init__(self, store: HistoryStore, rng: random.Random | None = None,
                 parent: QWidget | None = None, *, specs: Mapping[str, ContractSpec] | None = None,
                 starting_balance: int | Callable[[], int] = 100_000, runs_dir: Path | None = None,
                 main_account: MainAccount | None = None,
                 mit_limit_ticks: Callable[[], int | None] = lambda: None,
                 now: Callable[[], datetime] = datetime.now):
        super().__init__(parent)
        self.store = store
        self.rng = rng or random.Random()
        self.specs = specs if specs is not None else DEFAULT_SPECS
        self._starting_balance = starting_balance  # a callable reads the current setting
        self._mit_limit_ticks = mit_limit_ticks    # 設定 → 觸價設定 of the main window
        self.runs_dir = runs_dir or store.path.parent / "replay_runs"
        self.main_account = main_account
        self.now = now
        self.feed: ReplayFeed | None = None
        self.run_mode = BROWSE
        self.hide_dates = False
        self.run_session: SessionInfo | None = None
        self.run: PracticeRun | None = None
        self.records: Records | None = None   # 檢討: the record being reviewed
        self._event_times: list[datetime] = []
        self._worker: ImportWorker | None = None
        self.last_notice = ""

        self.setWindowTitle("回放")
        self.setStyleSheet(theme.WINDOW_QSS + EXTRA_QSS)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._build_ui()
        self._build_menus()
        self.resize(1600, 900)
        self._on_mode_changed()
        self._update_controls()

    # ==== layout ==================================================================

    def _build_ui(self) -> None:
        central = QWidget(objectName="central")
        root = QVBoxLayout(central)
        root.setContentsMargins(6, 6, 6, 6)

        setup = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem("練習", PRACTICE)
        self.mode.addItem("瀏覽", BROWSE)
        self.mode.addItem("檢討", REVIEW)
        self.mode.currentIndexChanged.connect(self._on_mode_changed)
        self.record = QComboBox()
        self.record.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.record.setMinimumWidth(260)
        self.record.currentIndexChanged.connect(self._reload_products)
        self.lbl_record = QLabel("紀錄")
        self.product = QComboBox()
        self.product.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.product.currentIndexChanged.connect(self._reload_dates)
        self.date = QDateEdit(calendarPopup=True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setMinimumWidth(self.date.fontMetrics().horizontalAdvance("2026-12-31") + 48)
        self.session = QComboBox()
        self.session.addItem("日盤 08:45", DAY_OPEN)
        self.session.addItem("夜盤 15:00", NIGHT_OPEN)
        self.btn_start = QPushButton("開始")
        self.btn_random = QPushButton("隨機開始")
        self.btn_random.setToolTip("從所選盤別（日盤／夜盤）中隨機選一個起點；練習模式會隱藏日期")
        self.btn_start.clicked.connect(self.start_selected)
        self.btn_random.clicked.connect(self.start_random)
        setup.addWidget(QLabel("模式"))
        setup.addWidget(self.mode)
        setup.addWidget(self.lbl_record)
        setup.addWidget(self.record)
        setup.addWidget(QLabel("商品"))
        setup.addWidget(self.product)
        setup.addWidget(QLabel("起點"))
        setup.addWidget(self.date)
        setup.addWidget(self.session)
        setup.addWidget(self.btn_start)
        setup.addWidget(self.btn_random)
        setup.addStretch(1)
        root.addLayout(setup)

        play = QHBoxLayout()
        play.addWidget(QLabel("週期"))
        self.freq_num = QComboBox()
        self.freq_unit = QComboBox()
        for name, _, _ in FREQ_UNITS:
            self.freq_unit.addItem(name)
        self._fill_freq_numbers()
        self.freq_num.currentIndexChanged.connect(self._on_freq_changed)
        self.freq_unit.currentIndexChanged.connect(self._on_freq_unit_changed)
        play.addWidget(self.freq_num)
        play.addWidget(self.freq_unit)
        play.addSpacing(16)
        self.btn_play = QPushButton("▶ 播放")
        self.btn_play.setFixedWidth(80)
        self.btn_play.clicked.connect(self.toggle_play)
        self.btn_minute = QPushButton("+1分")
        self.btn_candle = QPushButton("+1根")
        self.btn_session = QPushButton("下一盤")
        self.btn_session.setToolTip("顯示到這一盤結束")
        self.btn_back = QPushButton("◀ 上一根")
        self.btn_back.setToolTip("隱藏最新的一根 K 棒（練習時不可用）")
        self.btn_latest = QPushButton("回到最新")
        self.btn_latest.setToolTip("也可以在圖上雙擊")
        self.btn_end = QPushButton("結束練習")
        self.btn_minute.clicked.connect(lambda: self._step(lambda f: f.step()))
        self.btn_candle.clicked.connect(lambda: self._step(lambda f: f.step_candle()))
        self.btn_session.clicked.connect(lambda: self._step(lambda f: f.step_session()))
        self.btn_back.clicked.connect(self.back_candle)
        self.btn_end.clicked.connect(lambda: self.end_practice())
        for b in (self.btn_play, self.btn_minute, self.btn_candle, self.btn_session, self.btn_back,
                  self.btn_latest, self.btn_end):
            play.addWidget(b)
        play.addSpacing(16)
        play.addWidget(QLabel("速度"))
        self.speed = QComboBox()
        for s in SPEEDS:
            self.speed.addItem(f"{s:g} 秒／根", s)
        self.speed.setCurrentIndex(SPEEDS.index(DEFAULT_SPEED))
        self.speed.currentIndexChanged.connect(self._on_speed)
        play.addWidget(self.speed)
        play.addStretch(1)
        root.addLayout(play)

        self.chart = CandleChart()
        self.chart.older_wanted.connect(self._load_older)
        self.btn_latest.clicked.connect(self.chart.follow_latest)
        self.trade_panel = TradePanel(self.specs)
        self.trade_panel.acted.connect(self._refresh)
        self.review_panel = ReviewPanel(self.specs)
        self.review_panel.prev_requested.connect(self.prev_event)
        self.review_panel.next_requested.connect(self.next_event)
        self.side = QStackedWidget()
        self.side.addWidget(self.trade_panel)
        self.side.addWidget(self.review_panel)
        self.side.setMinimumWidth(460)
        split = QSplitter(Qt.Orientation.Horizontal)
        chart_box = QWidget()
        box = QVBoxLayout(chart_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self.chart, 1)
        box.addWidget(self.chart.scrollbar)
        split.addWidget(chart_box)
        split.addWidget(self.side)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        root.addWidget(split, 1)
        self.setCentralWidget(central)

        bar = self.statusBar()
        self.lbl_time = QLabel("")
        self.lbl_mode = QLabel("")
        self.lbl_source = QLabel("")
        for w in (self.lbl_source, self.lbl_mode, self.lbl_time):
            bar.addPermanentWidget(w)

    def _build_menus(self) -> None:
        m = self.menuBar().addMenu("檔案")
        a = QAction("匯入 1 分 K CSV…", self)
        a.triggered.connect(self.import_csv)
        m.addAction(a)
        m.addSeparator()
        a = QAction("關閉", self)
        a.triggered.connect(self.close)
        m.addAction(a)
        m = self.menuBar().addMenu("設定")
        a = QAction("回放設定…", self)
        a.triggered.connect(self.open_settings)
        m.addAction(a)

    # ==== candle frequency: [1/5/10/15/30] | [分/時/日] ================================

    def _fill_freq_numbers(self, keep: int | None = None) -> None:
        _, _, numbers = FREQ_UNITS[self.freq_unit.currentIndex()]
        self.freq_num.blockSignals(True)
        self.freq_num.clear()
        for n in numbers:
            self.freq_num.addItem(str(n), n)
        i = self.freq_num.findData(keep)
        self.freq_num.setCurrentIndex(i if i >= 0 else 0)
        self.freq_num.setEnabled(len(numbers) > 1)
        self.freq_num.blockSignals(False)

    def _on_freq_unit_changed(self) -> None:
        self._fill_freq_numbers(keep=self.freq_num.currentData())
        self._on_freq_changed()

    def _on_freq_changed(self) -> None:
        self.set_interval(self.interval)

    def select_interval(self, interval: int) -> None:
        """Set both drop-downs to `interval` (minutes, or DAILY) and apply it."""
        if is_daily(interval):
            unit, n = 2, interval // DAILY
        elif interval % 60 == 0:
            unit, n = 1, interval // 60
        else:
            unit, n = 0, interval
        self.freq_unit.blockSignals(True)
        self.freq_unit.setCurrentIndex(unit)
        self.freq_unit.blockSignals(False)
        self._fill_freq_numbers(keep=n)
        self._on_freq_changed()

    # ==== 回放設定 =========================================================================

    def open_settings(self) -> None:
        dlg = ReplaySettingsDialog(self.starting_balance, self.specs, self)
        if dlg.exec():
            self.set_practice_balance(dlg.balance.value())

    def apply_mit_setting(self) -> None:
        """Use the main window's 觸價設定 in the running practice (called again when it changes)."""
        if self.run is not None:
            self.run.engine.mit_limit_ticks = self._mit_limit_ticks()

    def set_practice_balance(self, value: int) -> None:
        self.store.set_meta(PRACTICE_BALANCE_KEY, str(value))
        when = "下一次練習開始生效" if self.practice else "開始練習時使用"
        self.message(f"練習起始資金已設為 {value:,}，{when}")

    # ==== choosing what to replay =====================================================

    @property
    def starting_balance(self) -> int:
        """回放設定's 練習起始資金; until it is set, the value given by the app (設定 → 起始資金)."""
        saved = self.store.get_meta(PRACTICE_BALANCE_KEY)
        if saved:
            return int(saved)
        b = self._starting_balance
        return b() if callable(b) else b

    @property
    def interval(self) -> int:
        _, minutes, _ = FREQ_UNITS[self.freq_unit.currentIndex()]
        return minutes * (self.freq_num.currentData() or 1)

    @property
    def practice(self) -> bool:
        return self.feed is not None and self.feed.practice

    def message(self, text: str) -> None:
        self.statusBar().showMessage(text, 15_000)

    def _on_mode_changed(self) -> None:
        review = self.mode.currentData() == REVIEW
        self.lbl_record.setVisible(review)
        self.record.setVisible(review)
        if review:
            self.reload_records()
        else:
            self._reload_products()

    def reload_records(self) -> None:
        current = self.record.currentData()
        self.record.blockSignals(True)
        self.record.clear()
        if self.main_account is not None:
            self.record.addItem("主視窗帳戶", MAIN_RECORD)
        if self.runs_dir.exists():
            for run in list_runs(self.runs_dir):
                self.record.addItem(run.label, run)
        i = next((k for k in range(self.record.count())
                  if _same_record(self.record.itemData(k), current)), 0)
        self.record.setCurrentIndex(i)
        self.record.blockSignals(False)
        self._reload_products()

    def _source(self) -> HistorySource | None:
        """Where the bars of the selected mode / record come from."""
        if self.mode.currentData() == REVIEW and self.record.currentData() == MAIN_RECORD:
            return self.main_account.history() if self.main_account else None
        return self.store

    def _reload_products(self) -> None:
        current = self.product.currentData()
        self.product.blockSignals(True)
        self.product.clear()
        rec = self.record.currentData() if self.mode.currentData() == REVIEW else None
        if self.mode.currentData() == REVIEW and rec is None:
            products: list[str] = []
        elif isinstance(rec, RunInfo):
            products = [rec.product]
        else:
            src = self._source()
            products = src.products() if src is not None else []  # type: ignore[attr-defined]
        for p in products:
            name = DEFAULT_SPECS[p].name if p in DEFAULT_SPECS else p
            self.product.addItem(f"{p}　{name}", p)
        i = self.product.findData(current)
        self.product.setCurrentIndex(i if i >= 0 else 0)
        self.product.blockSignals(False)
        if not products:
            if self.mode.currentData() == REVIEW:
                self.message("沒有可檢討的紀錄" if rec is None else "這個紀錄沒有 K 線資料")
            else:
                self.message("沒有歷史資料，請先匯入 CSV（檔案 → 匯入 1 分 K CSV…）")
        self._reload_dates()
        self._update_controls()

    def reload_products(self) -> None:
        self._reload_products()

    def _reload_dates(self) -> None:
        product = self.product.currentData()
        src = self._source()
        if not product or src is None:
            return
        rec = self.record.currentData() if self.mode.currentData() == REVIEW else None
        sessions = src.sessions(product)
        if not sessions:
            return
        first, last = sessions[0].open.date(), sessions[-1].open.date()
        self.date.setDateRange(QDate(first.year, first.month, first.day),
                               QDate(last.year, last.month, last.day))
        if isinstance(rec, RunInfo):
            d = rec.start
            self.date.setDate(QDate(d.year, d.month, d.day))
            self.session.setCurrentIndex(0 if session_kind(d).name == "DAY" else 1)
        elif self.feed is None or self.mode.currentData() == REVIEW:
            self.date.setDate(QDate(last.year, last.month, last.day))

    # ==== starting a run ============================================================

    def _new_feed(self) -> ReplayFeed | None:
        product = self.product.currentData()
        src = self._source()
        if not product or src is None:
            self.message("沒有資料可以回放")
            return None
        return ReplayFeed(src, product, self.interval, practice=self.mode.currentData() == PRACTICE)

    def start_selected(self) -> None:
        feed = self._new_feed()
        if feed is None:
            return
        when = datetime.combine(self.date.date().toPyDate(), self.session.currentData())
        kind = session_kind(when)
        i = feed.find_session(when, kind)
        if i is None:
            self._notify("沒有資料", f"{feed.product} 沒有任何{kind.value}資料。", QMessageBox.Icon.Warning)
            return
        self._begin(feed, i, hide=False)
        if feed.sessions[i].open != when:
            # make the substitution impossible to miss: a 練習 on the wrong session is wasted
            self._notify("起點已調整", f"{when:%Y-%m-%d} 沒有{kind.value}資料。\n"
                                    f"改從有資料的 {feed.sessions[i].label} 開始。")
            self.message(f"{when:%Y-%m-%d} {kind.value}沒有資料，改從 {feed.sessions[i].label} 開始")

    def start_random(self) -> None:
        if self.mode.currentData() == REVIEW:
            return
        feed = self._new_feed()
        if feed is None:
            return
        kind = session_kind(datetime.combine(datetime.min.date(), self.session.currentData()))
        i = feed.random_session(self.rng, kind)  # respects the chosen 日盤 / 夜盤
        if i is None:
            self._notify("沒有資料", f"{feed.product} 沒有足夠的{kind.value}資料，無法隨機選擇起點。",
                         QMessageBox.Icon.Warning)
            return
        self._begin(feed, i, hide=feed.practice)
        if not feed.practice:
            self.message(f"隨機起點：{feed.sessions[i].label}")

    def _begin(self, feed: ReplayFeed, index: int, hide: bool) -> None:
        self.pause()
        self._finish_run()
        self.run = None
        feed.start(index)
        self.feed = feed
        self.run_mode = self.mode.currentData()
        self.hide_dates = hide
        self.run_session = feed.sessions[index]
        self.records = None
        self._event_times = []
        if self.run_mode == PRACTICE:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            created = self.now()
            self.run = PracticeRun(self._run_path(created), self.specs, self.starting_balance,
                                   feed.product, self.run_session, created)
            self.apply_mit_setting()
            self.trade_panel.hide_codes = hide
            self.trade_panel.set_engine(self.run.engine)
            self.trade_panel.show_message(f"起始資金 {self.starting_balance:,}；按「+1分」或「播放」開始")
            self.side.setCurrentWidget(self.trade_panel)
        elif self.run_mode == REVIEW:
            rec = self.record.currentData()
            if isinstance(rec, RunInfo):
                self.records = load_run_records(rec.path)
                self.review_panel.title.setText(rec.label)
            elif self.main_account is not None:
                self.records = self.main_account.records(feed.product)
                self.review_panel.title.setText(f"主視窗帳戶：{feed.product}")
            self._event_times = self.records.event_times() if self.records else []
            self.side.setCurrentWidget(self.review_panel)
        self.side.setVisible(self.run_mode != BROWSE)
        self._refresh()
        self.chart.reset_zoom()
        self._update_controls()

    def _run_path(self, created: datetime) -> Path:
        base = f"{created:%Y%m%d_%H%M%S}"
        path, k = self.runs_dir / f"{base}.db", 1
        while path.exists():
            k += 1
            path = self.runs_dir / f"{base}_{k}.db"
        return path

    def _finish_run(self) -> None:
        if self.run is not None and not self.run.finished:
            self.run.finish()

    # ==== playback ==================================================================

    def toggle_play(self) -> None:
        if self.timer.isActive():
            self.pause()
        elif self.feed is not None:
            self.timer.start(int(self.speed.currentData() * 1000))
            self._update_controls()

    def pause(self) -> None:
        self.timer.stop()
        self._update_controls()

    def _on_speed(self) -> None:
        if self.timer.isActive():
            self.timer.setInterval(int(self.speed.currentData() * 1000))

    def _tick(self) -> None:
        self._step(lambda f: f.step())

    def _step(self, move) -> None:
        feed = self.feed
        if feed is None:
            return
        before = feed.cursor
        ok = move(feed)
        if self.run is not None and not self.run.finished and feed.practice:
            for i in range(before + 1, feed.cursor + 1):  # every revealed minute goes through the engine
                reference, volume = feed.day_context(i)
                self.run.engine.advance(feed.minutes[i], reference, volume)
        if not ok:
            self.pause()
            if feed.practice:
                self.end_practice("資料結束")
            else:
                self.message("資料結束")
        self._refresh()

    def back_candle(self) -> None:
        if self.feed is None or self.feed.practice:
            return
        if self.feed.back_candle():
            self._refresh()

    def set_interval(self, interval: int) -> None:
        if self.feed is not None:
            self.feed.set_interval(interval)
            self._refresh()

    def end_practice(self, reason: str = "") -> None:
        """Practice ends: orders are cancelled, dates are shown and the run continues as 瀏覽."""
        if self.feed is None or not self.feed.practice:
            return
        self.pause()
        self.feed.practice = False
        self.hide_dates = False
        start = self.run_session.label if self.run_session else ""
        result = ""
        if self.run is not None:
            kept = self.run.finish()
            eng = self.run.engine
            realized = sum(t.net for t in eng.account.closed_trades)
            result = f"權益數 {eng.equity():,}，已實現損益 {realized:+,}。" + \
                ("紀錄已儲存，可在「檢討」模式重播。" if kept else "沒有下單，未儲存紀錄。")
            self.trade_panel.hide_codes = False
            self.trade_panel.set_engine(eng, trading=False)
        self.message(f"{reason + '，' if reason else ''}練習結束。起點：{start}。{result}")
        self._refresh()
        self._update_controls()

    def _load_older(self) -> None:
        if self.feed is not None and self.feed.load_older():
            self._refresh(prepended=True)

    # ==== review navigation ============================================================

    def next_event(self) -> None:
        feed = self.feed
        if feed is None or not self._event_times:
            return
        after = feed.current.start + MINUTE if feed.current else datetime.min
        t = next((x for x in self._event_times if x >= after), None)
        if t is None:
            self.message("之後沒有紀錄")
            return
        target = t.replace(second=0, microsecond=0)
        while (feed.current is None or feed.current.start < target) and feed.step():
            pass
        self._refresh()

    def prev_event(self) -> None:
        feed = self.feed
        if feed is None or feed.current is None or not self._event_times:
            return
        earlier = [x for x in self._event_times if x < feed.current.start]
        if not earlier:
            self.message("之前沒有紀錄")
            return
        feed.seek(earlier[-1])
        self._refresh()

    # ==== display ===================================================================

    def _overlay_records(self) -> Records | None:
        if self.run is not None and self.run_mode == PRACTICE:
            return self.run.records()
        if self.run_mode == REVIEW:
            return self.records
        return None

    def _lasts(self, records: Records, close: int, until: datetime) -> dict[str, int]:
        """Prices for unrealized P&L: the series price for the charted products (all of them
        in practice); other products use their last fill before `until`."""
        if records.products is None:
            return {p: close for p in self.specs}
        lasts = {p: close for p in records.products}
        for f in records.fills:
            if f.time < until and f.product not in lasts:
                lasts[f.product] = f.price
        return lasts

    def _refresh(self, prepended: bool = False) -> None:
        f = self.feed
        if f is None:
            return
        self.chart.set_data(f.candles, f.series.ma, f.interval, self.hide_dates, prepended)
        m = f.current
        records = self._overlay_records()
        if records is not None and m is not None:
            until = m.start + MINUTE
            state = review_at(records, self.specs, until)
            self.chart.set_overlay(
                [ChartLine(ln.price, ln.start, ln.end, ln.buy, ln.mit) for ln in state.lines],
                [ChartMark(x.time, x.price, x.side is Side.BUY, x.close_qty == 0) for x in state.fills])
            if self.run_mode == REVIEW:
                self.review_panel.show_state(state, self._lasts(records, m.close, until))
        else:
            self.chart.set_overlay([], [])
        if self.run is not None and self.run_mode == PRACTICE:
            self.trade_panel.refresh()
        if m is None:
            self.lbl_time.setText("尚未開始")
            self.lbl_source.setText("")
        else:
            sess = session_open(m.start)
            kind = session_kind(sess).value if sess else ""
            fmt = "%H:%M" if self.hide_dates else "%Y-%m-%d %H:%M"
            self.lbl_time.setText(f"回放時間 {m.start:{fmt}}　{kind}")
            src = {CSV: "CSV", ACCOUNT: "主視窗記錄的 K 線"}.get(m.source, "Shioaji 即時")
            self.lbl_source.setText(f"資料：{src}" + ("（不完整的分鐘）" if m.partial else ""))
        mode = {PRACTICE: "練習", BROWSE: "瀏覽", REVIEW: "檢討"}[self.run_mode]
        if self.run_mode == PRACTICE and not f.practice:
            mode = "練習結束（瀏覽）"
        self.lbl_mode.setText(f"模式：{mode}" + ("（日期隱藏）" if self.hide_dates else ""))

    def _update_controls(self) -> None:
        running = self.feed is not None
        playing = self.timer.isActive()
        for b in (self.btn_play, self.btn_minute, self.btn_candle, self.btn_session, self.btn_latest):
            b.setEnabled(running)
        self.btn_play.setText("❚❚ 暫停" if playing else "▶ 播放")
        self.btn_back.setEnabled(running and not self.practice)
        self.btn_end.setEnabled(self.practice)
        self.mode.setEnabled(not self.practice)  # can't switch away mid-practice; use 結束練習
        review = self.mode.currentData() == REVIEW
        self.btn_random.setEnabled(not review and self.product.count() > 0)
        self.btn_start.setEnabled(self.product.count() > 0)
        run_record = review and isinstance(self.record.currentData(), RunInfo)
        self.date.setEnabled(not run_record)
        self.session.setEnabled(not run_record)
        if not running:
            self.side.setVisible(False)

    # ==== import ====================================================================

    def import_csv(self) -> None:
        if self._worker is not None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "匯入 1 分 K CSV", self.import_start_path(),
                                              "CSV (*.csv);;所有檔案 (*)")
        if not path:
            return
        products = list(PRODUCTS)
        names = [f"{p}　{DEFAULT_SPECS[p].name}" for p in products]
        name, ok = QInputDialog.getItem(self, "匯入 CSV", "這個檔案的商品：", names,
                                        products.index(guess_product(path)), False)
        if not ok:
            return
        self.start_import(path, products[names.index(name)])

    def import_start_path(self) -> str:
        """Where the file dialog opens: the last imported file, or its folder if the file is gone."""
        last = self.store.get_meta(LAST_IMPORT_KEY)
        if last and Path(last).exists():
            return last
        if last and Path(last).parent.is_dir():
            return str(Path(last).parent)
        return ""

    def start_import(self, path: str, product: str) -> ImportWorker:
        self.store.set_meta(LAST_IMPORT_KEY, str(Path(path)))
        self.pause()
        dlg = QProgressDialog(f"匯入 {Path(path).name}…", "取消", 0, 1000, self)
        dlg.setWindowTitle("匯入 CSV")
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        worker = ImportWorker(path, product, self.store.path)
        worker.progressed.connect(lambda f: dlg.setValue(int(f * 1000)))
        dlg.canceled.connect(worker.cancel)

        def finished() -> None:
            dlg.close()
            self._worker = None
            self._reload_products()

        def done(stats: ImportStats) -> None:
            finished()
            title = "匯入已取消" if stats.cancelled else "匯入完成"
            self._notify(title, import_summary(product, stats))

        def failed(text: str) -> None:
            finished()
            self._notify("無法匯入", text, QMessageBox.Icon.Warning)

        worker.done.connect(done)
        worker.failed.connect(failed)
        self._worker = worker
        worker.start()
        dlg.show()
        return worker

    def _notify(self, title: str, text: str,
                icon: QMessageBox.Icon = QMessageBox.Icon.Information) -> None:
        """Non-blocking message box (the window stays usable)."""
        box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.open()
        self.last_notice = text

    def closeEvent(self, e: QCloseEvent) -> None:
        self.pause()
        self._finish_run()
        if self._worker is not None:
            self._worker.cancel()
            self._worker.wait()
        super().closeEvent(e)


def _same_record(a: object, b: object) -> bool:
    if isinstance(a, RunInfo) and isinstance(b, RunInfo):
        return a.path == b.path
    return a == b
