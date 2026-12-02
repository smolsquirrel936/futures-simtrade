"""Small widgets and helpers shared by the main window and the replay window."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGridLayout, QLabel

from ..core.models import OrderType, Side
from . import theme
from .ladder import COL_BUY_MIT, COL_BUY_ORD, COL_SELL_MIT, COL_SELL_ORD

CELL_ACTIONS = {
    COL_BUY_MIT: (Side.BUY, OrderType.MIT),
    COL_BUY_ORD: (Side.BUY, OrderType.LIMIT),
    COL_SELL_ORD: (Side.SELL, OrderType.LIMIT),
    COL_SELL_MIT: (Side.SELL, OrderType.MIT),
}


def chip(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "chip")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def value_label(align=Qt.AlignmentFlag.AlignRight) -> QLabel:
    label = QLabel("")
    label.setProperty("role", "value")
    label.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    return label


def set_text(label: QLabel, text: str, color: str = theme.TEXT) -> None:
    if label.text() != text:
        label.setText(text)
    if label.property("color") != color:
        label.setProperty("color", color)
        label.setStyleSheet(f"color: {color};")


def set_order_total(label: QLabel, qty_by_price: dict[int, int]) -> None:
    """Unfilled lots of one ladder column, shown above its 刪 button; blank when there are none."""
    total = sum(qty_by_price.values())
    set_text(label, str(total) if total else "")


def pnl_color(v: float | int) -> str:
    return theme.UP if v > 0 else theme.DOWN if v < 0 else theme.TEXT


def seven_columns() -> QGridLayout:
    """A grid whose 7 columns line up with the ladder's columns."""
    g = QGridLayout()
    g.setSpacing(1)
    for c in range(7):
        g.setColumnStretch(c, 1)
    return g


def chip_grid(rows: tuple[tuple[tuple[str, QLabel], ...], ...]) -> QGridLayout:
    """Rows of (chip text, value label) pairs, 3 pairs per row."""
    g = QGridLayout()
    g.setSpacing(2)
    for r, row in enumerate(rows):
        for c, (text, value) in enumerate(row):
            g.addWidget(chip(text), r, c * 2)
            g.addWidget(value, r, c * 2 + 1)
    for c in range(6):
        g.setColumnStretch(c, 2 if c % 2 else 1)
    return g
