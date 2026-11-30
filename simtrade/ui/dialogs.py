"""設定, 產生報表 and 行情控制 dialogs."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from PyQt6.QtCore import QDate, Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QKeyEvent
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from keyring.errors import KeyringError

from .. import credentials
from ..core.contracts import DEFAULT_SPECS, ContractSpec
from ..report.builder import INTERVALS, ReportInput, build_report, write_report

if TYPE_CHECKING:
    from ..app import AppContext
    from .main_window import MainWindow

SPEC_COLUMNS = (("commission", "手續費"), ("original_margin", "原始保證金"),
                ("maintenance_margin", "維持保證金"), ("tax_rate", "期交稅率"))


# ---- 設定 ------------------------------------------------------------------------

class SettingsDialog(QDialog):
    def __init__(self, ctx: "AppContext", parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("設定")
        self.resize(560, 300)
        tabs = QTabWidget()

        # 商品規格
        spec_tab = QWidget()
        v = QVBoxLayout(spec_tab)
        self.table = QTableWidget(len(ctx.specs), len(SPEC_COLUMNS))
        self.table.setHorizontalHeaderLabels([label for _, label in SPEC_COLUMNS])
        self.table.setVerticalHeaderLabels([f"{s.name} ({p})" for p, s in ctx.specs.items()])
        self.table.horizontalHeader().setStretchLastSection(True)
        self._fill_specs(ctx.specs)
        restore = QPushButton("還原預設值")
        restore.clicked.connect(lambda: self._fill_specs(DEFAULT_SPECS))
        v.addWidget(self.table)
        v.addWidget(QLabel("金額單位：新台幣，手續費為每口單邊。期交稅率 0.00002 = 十萬分之二。"))
        v.addWidget(restore, alignment=Qt.AlignmentFlag.AlignLeft)
        tabs.addTab(spec_tab, "商品規格")

        # 一般
        general = QWidget()
        form = QFormLayout(general)
        s = ctx.settings
        self.seed = QSpinBox(maximum=200_000, minimum=1_000, value=s.seed_price, singleStep=100)
        self.balance = QSpinBox(maximum=2_000_000_000, minimum=1, value=s.starting_balance, singleStep=10_000)
        self.balance.setGroupSeparatorShown(True)
        self.ignore = QCheckBox("忽略交易時段（開發測試用，休市時也可下單與跳動行情）")
        self.ignore.setChecked(s.ignore_session_hours)
        form.addRow("初始價格", self.seed)
        form.addRow("", QLabel("首次啟動或「行情 → 重設行情」時使用。"))
        form.addRow("起始資金", self.balance)
        form.addRow("", QLabel("首次啟動及「帳戶重置」的預設金額。"))
        form.addRow(self.ignore)
        tabs.addTab(general, "一般")
        tabs.addTab(self._build_mit_tab(), "觸價設定")
        tabs.addTab(self._build_source_tab(), "行情來源")
        self.source_changed = False

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("確定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

    def _build_mit_tab(self) -> QWidget:
        tab = QWidget()
        v = QVBoxLayout(tab)
        s = self.ctx.settings
        v.addWidget(QLabel("觸價下單設定：價格碰到觸價時"))
        self.mit_market = QRadioButton("以市價送出委託")
        self.mit_limit = QRadioButton("以指定價格送出委託")
        (self.mit_limit if s.mit_send == "limit" else self.mit_market).setChecked(True)
        v.addWidget(self.mit_market)
        v.addWidget(self.mit_limit)
        self.mit_ticks = QSpinBox(minimum=0, maximum=50, value=s.mit_ticks)
        self.mit_ticks.setEnabled(self.mit_limit.isChecked())
        self.mit_limit.toggled.connect(self.mit_ticks.setEnabled)
        row = QHBoxLayout()
        row.addWidget(QLabel("指定價格下單檔次間距"))
        row.addWidget(self.mit_ticks)
        row.addWidget(QLabel("個 Ticks"))
        row.addStretch(1)
        v.addLayout(row)
        for text in ("買進：價位遞增，賣出：價位遞減。",
                     "0：以觸發當下的成交價下限價單；1：向上（買）或向下（賣）一個價位，依此類推。",
                     "限價單未成交時會留在委託欄，直到成交、刪單或收盤。超出漲跌停時以漲跌停價下單。",
                     "觸價單可設在成交價之上或之下：之上等價格漲到觸價、之下等價格跌到觸價時觸發。"):
            label = QLabel("・" + text)
            label.setWordWrap(True)
            v.addWidget(label)
        v.addStretch(1)
        return tab

    def _build_source_tab(self) -> QWidget:
        tab = QWidget()
        v = QVBoxLayout(tab)
        self.src_sim = QRadioButton("模擬行情（隨機產生，可手動控制）")
        self.src_sj = QRadioButton("永豐 Shioaji 即時行情")
        (self.src_sj if self.ctx.settings.data_source == "shioaji" else self.src_sim).setChecked(True)
        v.addWidget(self.src_sim)
        v.addWidget(self.src_sj)

        self._cred_before = credentials.load()
        before = self._cred_before
        self.api_key = QLineEdit(before.api_key if before else "")
        self.api_key.setPlaceholderText("API Key")
        self.secret_key = QLineEdit(before.secret_key if before else "")
        self.secret_key.setPlaceholderText("Secret Key")
        self.secret_key.setEchoMode(QLineEdit.EchoMode.Password)
        show = QCheckBox("顯示 Secret Key")
        show.toggled.connect(lambda on: self.secret_key.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        clear = QPushButton("清除已儲存的金鑰")
        clear.clicked.connect(self._clear_keys)
        form = QFormLayout()
        form.addRow("API Key", self.api_key)
        form.addRow("Secret Key", self.secret_key)
        form.addRow("", show)
        v.addLayout(form)
        v.addWidget(clear, alignment=Qt.AlignmentFlag.AlignLeft)

        notes = [
            "金鑰儲存在 Windows 認證管理員，不會寫入資料庫或設定檔。",
            "本程式以 Shioaji 模擬模式登入，只接收行情，不會送出任何真實委託；所有下單仍在本機模擬成交。",
            "請避免頻繁重新連線：短時間內多次登入可能被永豐暫停使用。",
        ]
        if before is not None and before.source == "env":
            notes.insert(0, "目前金鑰來自環境變數 SHIOAJI_API_KEY / SHIOAJI_SECRET_KEY；按確定會另存到 Windows 認證管理員。")
        for text in notes:
            label = QLabel("・" + text)
            label.setWordWrap(True)
            v.addWidget(label)
        v.addStretch(1)
        return tab

    def _clear_keys(self) -> None:
        credentials.clear()
        self._cred_before = credentials.load()  # may still find environment variables
        self.api_key.clear()
        self.secret_key.clear()
        QMessageBox.information(self, "清除金鑰", "已從 Windows 認證管理員移除 Shioaji 金鑰。")

    def _apply_source(self) -> bool:
        """Validate and store the 行情來源 tab. False keeps the dialog open."""
        ctx = self.ctx
        new_source = "shioaji" if self.src_sj.isChecked() else "simulated"
        key, secret = self.api_key.text().strip(), self.secret_key.text().strip()
        if new_source == "shioaji" and not (key and secret):
            QMessageBox.warning(self, "行情來源", "使用 Shioaji 即時行情需要輸入 API Key 與 Secret Key。")
            return False
        before = self._cred_before
        keys_changed = before is None or (key, secret) != (before.api_key, before.secret_key)
        changed = new_source != ctx.settings.data_source or (new_source == "shioaji" and keys_changed)

        eng = ctx.engine
        busy = eng.active_orders() or any(eng.account.position(p) for p in ctx.specs)
        if changed and busy and QMessageBox.question(
                self, "切換行情來源",
                "切換行情來源會刪除所有委託與觸價單。\n"
                "未平倉部位會保留，但損益改以新行情計算；兩邊價格差距大時，可能觸發追繳或強制平倉。\n確定切換？"
        ) != QMessageBox.StandardButton.Yes:
            return False

        if key and secret and (before is None or keys_changed or before.source != "keyring"):
            try:
                credentials.save(key, secret)
            except KeyringError as e:
                QMessageBox.critical(self, "無法儲存金鑰", f"Windows 認證管理員無法使用：{e}")
                return False
        ctx.settings.data_source = new_source
        self.source_changed = changed
        return True

    def _fill_specs(self, specs) -> None:
        for r, spec in enumerate(specs.values()):
            for c, (field, _) in enumerate(SPEC_COLUMNS):
                item = QTableWidgetItem(str(getattr(spec, field)))
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)

    def _read_specs(self) -> dict[str, ContractSpec]:
        out = {}
        for r, (p, spec) in enumerate(self.ctx.specs.items()):
            kw = {}
            for c, (field, label) in enumerate(SPEC_COLUMNS):
                text = self.table.item(r, c).text().strip().replace(",", "")
                try:
                    kw[field] = Decimal(text) if field == "tax_rate" else int(text)
                except (ValueError, InvalidOperation):
                    raise ValueError(f"{spec.name}：{label}「{text}」不是有效數字")
            new = replace(spec, **kw)
            try:
                new.validate()
            except ValueError as e:
                raise ValueError(f"{spec.name}：{e}")
            out[p] = new
        return out

    def accept(self) -> None:
        try:
            specs = self._read_specs()
        except ValueError as e:
            QMessageBox.warning(self, "設定錯誤", str(e))
            return
        if not self._apply_source():
            return
        ctx = self.ctx
        ctx.specs.update(specs)  # in place: engine and account share this dict
        ctx.storage.save_specs(ctx.specs)
        s = ctx.settings
        s.seed_price, s.starting_balance = self.seed.value(), self.balance.value()
        s.ignore_session_hours = self.ignore.isChecked()
        ctx.engine.ignore_session_hours = s.ignore_session_hours
        s.mit_send = "limit" if self.mit_limit.isChecked() else "market"
        s.mit_ticks = self.mit_ticks.value()
        ctx.engine.mit_limit_ticks = s.mit_limit_ticks
        ctx.save_settings()
        super().accept()


# ---- 產生報表 ----------------------------------------------------------------------

class ReportDialog(QDialog):
    def __init__(self, ctx: "AppContext", parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("產生報表")
        today = ctx.calendar.classify(ctx.clock()).trading_day
        acct = ctx.engine.account
        first = min((f.trading_day for f in acct.fills), default=today)

        self.start = QDateEdit(_qdate(today), calendarPopup=True, displayFormat="yyyy-MM-dd")
        self.end = QDateEdit(_qdate(today), calendarPopup=True, displayFormat="yyyy-MM-dd")
        btn_today = QPushButton("本交易日")
        btn_today.clicked.connect(lambda: (self.start.setDate(_qdate(today)), self.end.setDate(_qdate(today))))
        btn_all = QPushButton("全部")
        btn_all.clicked.connect(lambda: (self.start.setDate(_qdate(first)), self.end.setDate(_qdate(today))))
        self.product = QComboBox()
        self.product.addItem("全部商品", None)
        for p, s in ctx.specs.items():
            self.product.addItem(f"{s.name} ({p})", p)
        self.interval = QComboBox()
        for minutes in INTERVALS:
            self.interval.addItem(f"{minutes} 分鐘", minutes)
        self.interval.setCurrentIndex(max(0, self.interval.findData(ctx.settings.report_interval)))
        self.folder = QLineEdit(str(ctx.report_dir()))
        browse = QPushButton("瀏覽…")
        browse.clicked.connect(self._browse)

        form = QFormLayout()
        dates = QHBoxLayout()
        for w in (self.start, QLabel("～"), self.end, btn_today, btn_all):
            dates.addWidget(w)
        form.addRow("交易日", dates)
        form.addRow("商品", self.product)
        form.addRow("K 線週期", self.interval)
        folder = QHBoxLayout()
        folder.addWidget(self.folder, 1)
        folder.addWidget(browse)
        form.addRow("輸出資料夾", folder)

        buttons = QDialogButtonBox()
        buttons.addButton("產生並開啟", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.path = None

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "選擇輸出資料夾", self.folder.text())
        if d:
            self.folder.setText(d)

    def accept(self) -> None:
        start, end = self.start.date().toPyDate(), self.end.date().toPyDate()
        if start > end:
            QMessageBox.warning(self, "日期錯誤", "起始日不可晚於結束日")
            return
        ctx = self.ctx
        acct = ctx.engine.account
        product, interval = self.product.currentData(), self.interval.currentData()
        ctx.save_bars()  # include the bars still forming
        data = ReportInput(list(ctx.engine.orders.values()), acct.fills, acct.closed_trades,
                           acct.cash_flows, ctx.specs, ctx.storage.load_bars(start, end, product))
        try:
            html = build_report(data, start, end, product, ctx.clock(), interval)
            self.path = write_report(html, self.folder.text(), start, end)
        except OSError as e:
            QMessageBox.critical(self, "無法寫入報表", str(e))
            return
        default_dir = str(ctx.base_dir / "reports")
        ctx.settings.report_dir = "" if self.folder.text() == default_dir else self.folder.text()
        ctx.settings.report_interval = interval
        ctx.save_settings()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path)))
        super().accept()


def _qdate(d: date) -> QDate:
    return QDate(d.year, d.month, d.day)


# ---- 行情控制 ----------------------------------------------------------------------

class FeedControlDialog(QDialog):
    """Manual price control. Arrow keys ±1 tick, PageUp/PageDown ±5 ticks."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("行情控制")
        self.setWindowFlag(Qt.WindowType.Tool)

        self.auto = QRadioButton("自動行情（隨機跳動）")
        self.manual = QRadioButton("手動行情（暫停自動跳動）")
        self.auto.toggled.connect(lambda on: on and window.set_feed_mode("auto"))
        self.manual.toggled.connect(lambda on: on and window.set_feed_mode("manual"))
        self.sync_mode(window.ctx.settings.feed_mode)

        grid = QGridLayout()
        for col, (label, ticks) in enumerate((("▲ 5", 5), ("▲ 1", 1), ("▼ 1", -1), ("▼ 5", -5))):
            b = QPushButton(label)
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _=False, t=ticks: window.move_price(t))
            grid.addWidget(b, 0, col)
        self.price = QSpinBox(minimum=1, maximum=200_000, singleStep=1)
        self.price.setGroupSeparatorShown(True)
        q = window.ctx.engine.quotes.get(window.product())
        self.price.setValue(q.last if q else window.ctx.settings.seed_price)
        jump = QPushButton("跳至此價")
        jump.clicked.connect(lambda: window.jump_price(self.price.value()))
        grid.addWidget(self.price, 1, 0, 1, 3)
        grid.addWidget(jump, 1, 3)

        layout = QVBoxLayout(self)
        layout.addWidget(self.auto)
        layout.addWidget(self.manual)
        layout.addLayout(grid)
        layout.addWidget(QLabel("快速鍵：↑/↓ 一檔，PageUp/PageDown 五檔。\n行情僅在交易時段跳動。"))

    def sync_mode(self, mode: str) -> None:
        for button, m in ((self.auto, "auto"), (self.manual, "manual")):
            button.blockSignals(True)
            button.setChecked(mode == m)
            button.blockSignals(False)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        ticks = {Qt.Key.Key_Up: 1, Qt.Key.Key_Down: -1,
                 Qt.Key.Key_PageUp: 5, Qt.Key.Key_PageDown: -5}.get(Qt.Key(e.key()))
        if ticks and not self.price.hasFocus():
            self.window_.move_price(ticks)
        else:
            super().keyPressEvent(e)
