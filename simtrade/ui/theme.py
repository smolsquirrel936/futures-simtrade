"""Colours and stylesheets. Taiwan convention: red = up / profit, green = down / loss."""

UI_FONT = "Microsoft JhengHei UI"
LADDER_FONT = "Microsoft JhengHei UI"

WINDOW_BG = "#2b2b2b"
CHIP_BG = "#4a4a4a"       # label cells (成交, 漲跌, ...)
VALUE_BG = "#000000"      # value cells
TEXT = "#ffffff"
MUTED = "#a0a0a0"
UP = "#ff3b3b"
DOWN = "#2fdc2f"

LADDER_BG = "#000000"
GRID = "#3a3a3a"
LAST_BG = "#ffff00"
FLAT_ON_LAST = "#000000"
LIMIT_UP_BG = "#e00000"
LIMIT_DOWN_BG = "#00b000"
AVG_BG = "#5b2a86"        # average price of the current position
MIT_BG = "#7c7c7c"
MIT_ACTIVE_BG = "#ffc83d"
MIT_TEXT = "#000000"
ORDER_ACTIVE_BG = "#1f4fbf"
RANGE_BG = "#1d3b5c"      # replay: the current 1-minute bar's high-low range (委量 columns)
HOVER_BOX = "#ffffff"     # outline drawn around the hovered row's 委量 + 價位 (and 觸價)

BUY_MKT_BG = "#ff86c8"
SELL_MKT_BG = "#24a83a"
BANNER_BG = "#b00020"

LADDER_QSS = f"""
QTableView {{
    background: {LADDER_BG}; color: {TEXT}; gridline-color: {GRID};
    border: 1px solid {GRID};
}}
QHeaderView::section {{
    background: #1c1c1c; color: {TEXT}; border: 1px solid {GRID};
    padding: 2px; font-weight: bold;
}}
"""

WINDOW_QSS = f"""
QMainWindow, QWidget#central {{ background: {WINDOW_BG}; }}
#central QLabel {{ color: {TEXT}; }}
#central QLabel[role="chip"] {{
    background: {CHIP_BG}; border: 1px solid #5c5c5c; padding: 2px 6px;
}}
#central QLabel[role="value"] {{
    background: {VALUE_BG}; border: 1px solid #5c5c5c; padding: 2px 6px;
    font-weight: bold; font-size: 11pt;
}}
QLabel#banner {{
    background: {BANNER_BG}; color: white; font-weight: bold; padding: 4px;
}}
QPushButton {{
    background: #e4e4e4; color: #000; border: 1px solid #8a8a8a; padding: 4px 2px;
    font-weight: bold;
}}
QPushButton:pressed {{ background: #bdbdbd; }}
QPushButton#buyMarket {{ background: {BUY_MKT_BG}; }}
QPushButton#sellMarket {{ background: {SELL_MKT_BG}; color: white; }}
QComboBox, QSpinBox {{
    background: white; color: black; padding: 1px 4px; font-weight: bold;
}}
#central QCheckBox {{ color: {TEXT}; }}
QMenuBar {{ background: #1c1c1c; color: {TEXT}; }}
QMenuBar::item:selected {{ background: #3d3d3d; }}
QStatusBar {{ background: #1c1c1c; color: {TEXT}; }}
QStatusBar QLabel {{ padding: 0 6px; color: {TEXT}; }}
"""
