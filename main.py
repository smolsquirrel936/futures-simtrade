"""期貨模擬交易 — entry point."""
import sys
from pathlib import Path

from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication

from simtrade.app import build_context
from simtrade.ui import theme
from simtrade.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("期貨模擬交易")
    app.setFont(QFont(theme.UI_FONT, 9))
    ctx = build_context(Path(__file__).resolve().parent)
    window = MainWindow(ctx)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
