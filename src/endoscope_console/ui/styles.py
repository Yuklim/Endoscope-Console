"""PyQt5 界面样式定义（清晰简洁的医疗操作台风格）。

所有平台统一用 Fusion 外观（见 app.main），再由这里的样式表细化，保证 Mac 与 Windows 显示一致。
图标放在 ``ui/assets``，通过 ``icons:`` 搜索路径引用，避免在样式表里写含中文的绝对路径。
"""

from pathlib import Path

from PyQt5.QtCore import QDir

QDir.addSearchPath("icons", str(Path(__file__).resolve().parent / "assets"))


def polish_combo_boxes(root) -> None:
    """给 root 下所有下拉框换上支持样式表的列表绘制器。

    Qt 默认的下拉列表不读取样式表里每一项的行高、内边距和悬停色，列表会显得拥挤；
    换成 QStyledItemDelegate 后 ``QComboBox QAbstractItemView::item`` 的规则才生效。
    """
    from PyQt5.QtWidgets import QComboBox, QStyledItemDelegate

    for combo in root.findChildren(QComboBox):
        if not isinstance(combo.itemDelegate(), QStyledItemDelegate):
            combo.setItemDelegate(QStyledItemDelegate(combo))

APP_STYLESHEET = """
QWidget {
    color: #1F2937;
    font-family: "PingFang SC", "Microsoft YaHei", "Helvetica Neue", sans-serif;
    font-size: 13px;
}

/* 只给窗口和弹窗铺底色；其余控件透明，避免白色卡片里的文字、复选框带灰底 */
QMainWindow, QDialog {
    background-color: #F4F6F9;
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
    background-color: transparent;
}

/* ---------- 输入框 ---------- */
QLineEdit, QPlainTextEdit {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 6px;
    padding: 5px 9px;
    selection-background-color: #BFDBFE;
    selection-color: #1E3A8A;
}

QLineEdit {
    min-height: 22px;
}

QLineEdit:hover, QPlainTextEdit:hover {
    border-color: #829AB1;
}

QLineEdit:focus, QPlainTextEdit:focus {
    border-color: #1D6FD8;
    background-color: #FBFDFF;
}

QLineEdit:read-only, QPlainTextEdit:read-only {
    background-color: #F8FAFC;
    color: #334E68;
}

QLineEdit:disabled, QPlainTextEdit:disabled {
    background-color: #F0F4F8;
    color: #9FB3C8;
    border-color: #D9E2EC;
}

/* ---------- 下拉框 ---------- */
QComboBox {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 6px;
    padding: 5px 30px 5px 9px;
    min-height: 22px;
}

QComboBox:hover {
    border-color: #829AB1;
}

QComboBox:focus, QComboBox:on {
    border-color: #1D6FD8;
}

QComboBox:disabled {
    background-color: #F0F4F8;
    color: #9FB3C8;
    border-color: #D9E2EC;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 28px;
    border: none;
    background: transparent;
}

QComboBox::down-arrow {
    image: url(icons:chevron-down.svg);
    width: 12px;
    height: 12px;
}

QComboBox::down-arrow:disabled {
    image: url(icons:chevron-down-disabled.svg);
}

QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 6px;
    padding: 4px;
    outline: 0;
    selection-background-color: #DBEAFE;
    selection-color: #1E3A8A;
}

QComboBox QAbstractItemView::item {
    min-height: 28px;
    padding: 0 8px;
    border-radius: 4px;
}

QComboBox QAbstractItemView::item:hover {
    background-color: #F0F4F8;
}

QComboBox QAbstractItemView::item:selected {
    background-color: #DBEAFE;
    color: #1E3A8A;
}

/* ---------- 复选框（含表格里的勾选框） ---------- */
QCheckBox {
    spacing: 6px;
    background: transparent;
}

QCheckBox::indicator, QTableView::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid #9FB3C8;
    border-radius: 4px;
    background-color: #FFFFFF;
}

QCheckBox::indicator:hover, QTableView::indicator:hover {
    border-color: #1D6FD8;
}

QCheckBox::indicator:checked, QTableView::indicator:checked {
    background-color: #1D6FD8;
    border-color: #1D6FD8;
    image: url(icons:check.svg);
}

QCheckBox::indicator:disabled {
    background-color: #F0F4F8;
    border-color: #D9E2EC;
}

/* ---------- 按钮 ---------- */
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #BCCCDC;
    border-radius: 6px;
    padding: 6px 14px;
    min-height: 20px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #F0F4F8;
    border-color: #829AB1;
}

QPushButton:pressed {
    background-color: #E2E8F0;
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

QPushButton[role="primary"]:disabled, QPushButton[role="success"]:disabled {
    background-color: #CBD5E1;
    color: #F8FAFC;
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

/* ---------- 表格 ---------- */
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #D9E2EC;
    border-radius: 6px;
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

QTableCornerButton::section {
    background-color: #F0F4F8;
    border: none;
}

/* ---------- 滚动条：细条、无箭头 ---------- */
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}

QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}

QScrollBar::handle:vertical {
    background: #BCCCDC;
    border-radius: 3px;
    min-height: 28px;
}

QScrollBar::handle:horizontal {
    background: #BCCCDC;
    border-radius: 3px;
    min-width: 28px;
}

QScrollBar::handle:hover {
    background: #829AB1;
}

QScrollBar::add-line, QScrollBar::sub-line {
    width: 0;
    height: 0;
}

QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}

/* ---------- 标签页 ---------- */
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

QTabBar::tab:hover:!selected {
    background-color: #D9E2EC;
}

QToolTip {
    background-color: #102A43;
    color: #FFFFFF;
    border: none;
    padding: 4px 8px;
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
