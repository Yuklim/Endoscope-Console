"""PyQt5 界面样式定义（清晰简洁的医疗操作台风格）。"""

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #F4F6F9;
    color: #1F2937;
    font-family: "PingFang SC", "Microsoft YaHei", "Helvetica Neue", sans-serif;
    font-size: 13px;
}

QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #D9E2EC;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #102A43;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QLineEdit, QComboBox, QPlainTextEdit {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 5px;
    padding: 5px 8px;
    min-height: 20px;
}

QLineEdit:focus, QComboBox:focus {
    border: 1.5px solid #1D6FD8;
}

QLineEdit:read-only, QPlainTextEdit:read-only {
    background-color: #F8FAFC;
    color: #334E68;
}

QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 5px;
    padding: 6px 14px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #F0F4F8;
}

QPushButton:disabled {
    background-color: #E2E8F0;
    color: #94A3B8;
    border-color: #CBD5E1;
}

QPushButton[role="primary"] {
    background-color: #1D6FD8;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}

QPushButton[role="primary"]:hover {
    background-color: #1558B0;
}

QPushButton[role="success"] {
    background-color: #1F8A4C;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}

QPushButton[role="success"]:hover {
    background-color: #166A39;
}

QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #D9E2EC;
    border-radius: 5px;
    gridline-color: #E2E8F0;
    selection-background-color: #DBEAFE;
    selection-color: #1E3A8A;
}

QHeaderView::section {
    background-color: #F0F4F8;
    color: #334E68;
    border: none;
    border-bottom: 1px solid #D9E2EC;
    padding: 6px;
    font-weight: 600;
}

QTabWidget::pane {
    border: 1px solid #D9E2EC;
    border-radius: 6px;
    background-color: #F4F6F9;
}

QTabBar::tab {
    background-color: #E2E8F0;
    color: #334E68;
    padding: 8px 18px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 500;
}

QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #1D6FD8;
    font-weight: 700;
}
"""

CONTEXT_BANNER_EMPTY = (
    "background-color: #E2E8F0; color: #475569; border-radius: 6px; "
    "padding: 8px 12px; font-weight: 600;"
)
CONTEXT_BANNER_PENDING = (
    "background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
    "border-radius: 6px; padding: 8px 12px; font-weight: 600;"
)
CONTEXT_BANNER_CONFIRMED = (
    "background-color: #DCFCE7; color: #166534; border: 1px solid #22C55E; "
    "border-radius: 6px; padding: 8px 12px; font-weight: 600;"
)

FEEDBACK_INFO = (
    "background-color: #E0F2FE; color: #075985; border-radius: 5px; padding: 6px 10px;"
)
FEEDBACK_SUCCESS = (
    "background-color: #DCFCE7; color: #166534; border-radius: 5px; padding: 6px 10px;"
)
FEEDBACK_ERROR = (
    "background-color: #FEE2E2; color: #991B1B; border-radius: 5px; padding: 6px 10px; "
    "font-weight: 600;"
)
