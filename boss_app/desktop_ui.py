"""Shared Qt widgets and visual layout for the local desktop application."""

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QStackedWidget, QStyledItemDelegate, QStyle, QStyleOptionButton, QStyleOptionViewItem,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .chat_transcript import ChatTranscript
from .config import DEFAULT_DAILY_APPLY_LIMIT, MAX_DAILY_APPLY_LIMIT
from .models.settings import DEFAULT_SETTINGS


INK = "#252A34"
MUTED = "#7C8391"
BLUE = "#2877EF"
LINE = "#E5E8EF"
FONT = "Microsoft YaHei UI"

STYLE = """
QWidget { color: #252A34; font-family: 'Microsoft YaHei UI'; font-size: 14px; }
QMainWindow, QWidget#Workspace, QStackedWidget, QWidget#Page { background: #FFFFFF; }
QFrame#Sidebar { background: #F6F7F9; border-right: 1px solid #E5E8EF; }
QFrame#TopBar { background: #FFFFFF; border-bottom: 1px solid #E5E8EF; }
QFrame#Footer { background: #FFFFFF; border-top: 1px solid #EEF0F4; }
QFrame#Card { background: #FFFFFF; border: 1px solid #E5E8EF; border-radius: 12px; }
QFrame#Connection { background: #EBEEF3; border: none; border-radius: 10px; }
QLabel { background: transparent; border: none; }
QLabel[role='title'] { font-size: 24px; font-weight: 600; letter-spacing: -0.6px; }
QLabel[role='section'] { font-size: 15px; font-weight: 600; }
QLabel[role='muted'] { color: #7C8391; font-size: 12px; }
QLabel[role='caption'] { color: #9399A5; font-size: 11px; }
QLabel[role='brand'] { font-size: 17px; font-weight: 600; }
QLabel[role='badge'] { color: #5C6A7F; background: #F1F4F8; border-radius: 5px; padding: 4px 8px; font-size: 11px; }
QLabel#EmptyState { color: #9299A6; font-size: 13px; }
QPushButton { background: #FFFFFF; border: 1px solid #E0E4EC; border-radius: 7px; padding: 7px 13px; min-height: 20px; }
QPushButton:hover { background: #F5F8FD; border-color: #C9D5E7; }
QPushButton:pressed { background: #EAF0F9; }
QPushButton:focus { border-color: #2877EF; }
QPushButton:disabled { color: #A7ADB8; background: #F6F7F9; border-color: #EBEDF2; }
QPushButton[variant='primary'] { color: #FFFFFF; background: #2877EF; border-color: #2877EF; font-weight: 600; }
QPushButton[variant='primary']:hover { background: #1D68DD; border-color: #1D68DD; }
QPushButton[variant='primary']:pressed { background: #195DC8; }
QPushButton[variant='primary']:disabled { background: #A8C6F6; border-color: #A8C6F6; }
QPushButton[variant='ghost'] { border-color: transparent; background: transparent; color: #6E7787; }
QPushButton[variant='ghost']:hover { background: #ECEFF4; color: #252A34; }
QPushButton[variant='nav'] { text-align: left; background: transparent; border: 1px solid transparent; padding: 10px 13px; border-radius: 8px; color: #626A78; }
QPushButton[variant='nav']:hover { background: #EBEEF3; }
QPushButton[variant='nav']:checked { background: #E6EDF9; color: #2269D2; font-weight: 600; }
QPushButton[variant='nav']:focus { border-color: #B5CFF7; }
QLineEdit, QComboBox, QPlainTextEdit { background: #FFFFFF; border: 1px solid #E0E4EC; border-radius: 7px; padding: 8px 10px; selection-background-color: #DCEAFF; selection-color: #252A34; }
QLineEdit:hover, QComboBox:hover, QPlainTextEdit:hover { border-color: #C7CFDC; }
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: #2877EF; }
QLineEdit { min-height: 20px; }
QLineEdit:disabled, QComboBox:disabled { background: #F6F7F9; color: #A0A6B2; }
QComboBox { min-height: 20px; padding-right: 24px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: none; width: 0px; height: 0px; border: none; }
QComboBox QAbstractItemView { background: #FFFFFF; border: 1px solid #E0E4EC; border-radius: 6px; padding: 4px; selection-background-color: #EAF2FF; selection-color: #2269D2; outline: none; }
QPlainTextEdit[view='quiet'] { background: #F8F9FB; border-color: #F0F2F6; color: #697384; }
QScrollArea#ChatTranscript, QWidget#ChatHistory { background: #F7F9FC; border: none; border-radius: 9px; }
QFrame#ChatBubble { background: #FFFFFF; border: 1px solid #E5E8EF; border-radius: 10px; }
QFrame#ChatBubble[sender='me'] { background: #EAF2FF; border-color: #D6E6FF; }
QFrame#ChatActionNote { background: transparent; border: none; }
QLabel#ChatMessageCaption, QLabel#ChatEmptyState { color: #7C8391; font-size: 11px; }
QFrame#ChatActionNote QLabel { color: #7C8391; font-size: 12px; }
QCheckBox { spacing: 8px; color: #535D6C; min-height: 24px; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #CCD3DF; border-radius: 4px; background: white; }
QCheckBox::indicator:checked { background: #2877EF; border-color: #2877EF; }
QCheckBox::indicator:hover { border-color: #2877EF; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: #FFFFFF; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 0; }
QScrollBar::handle:vertical { background: #D8DDE6; border-radius: 3px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #B9C1CE; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { height: 7px; background: transparent; }
QScrollBar::handle:horizontal { background: #D8DDE6; border-radius: 3px; min-width: 28px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QTableWidget { background: #FFFFFF; border: none; gridline-color: transparent; selection-background-color: #EDF4FF; selection-color: #252A34; outline: none; }
QTableWidget::item { padding: 9px 12px; border-bottom: 1px solid #F0F2F6; }
QTableWidget::item:hover { background: #F7F9FD; }
QTableWidget::item:selected { background: #EDF4FF; color: #252A34; }
QHeaderView { background: transparent; }
QHeaderView::section { background: #F7F8FA; color: #89919F; border: none; border-bottom: 1px solid #EEF0F4; font-size: 11px; padding: 9px 12px; font-weight: 400; }
QSplitter::handle { background: #FFFFFF; }
QMenu { background: #FFFFFF; border: 1px solid #E0E4EC; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 9px 18px; border-radius: 5px; }
QMenu::item:selected { background: #EDF4FF; color: #2269D2; }
QToolTip { color: #FFFFFF; background: #343C4B; border: none; padding: 7px; }
"""

PATHS = {
    "briefcase": '<rect x="3" y="7" width="18" height="14" rx="3"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 12a23 23 0 0 0 18 0M10 12v3h4v-3"/>',
    "plan": '<rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    "jobs": '<rect x="3" y="6" width="18" height="15" rx="3"/><path d="M8 6V4h8v2M3 12h18M10 12v3h4v-3"/>',
    "chat": '<path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-1 1v-8.5A8.5 8.5 0 0 1 11.5 4H13a8 8 0 0 1 8 7.5Z"/><path d="M8 10h8M8 14h5"/>',
    "settings": '<path d="m9 3-.7 2.3-2.3 1L3.7 6l-1.5 2.6 1.5 1.8v3.2l-1.5 1.8L3.7 18l2.3-.3 2.3 1L9 21h3l.7-2.3 2.3-1 2.3.3 1.5-2.6-1.5-1.8v-3.2l1.5-1.8L17.3 6l-2.3.3-2.3-1L12 3Z"/><circle cx="10.5" cy="12" r="3"/>',
    "upload": '<path d="M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
    "spark": '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5ZM20 2v4m-2-2h4"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
    "refresh": '<path d="M20 10a8 8 0 0 0-14-5L3 8m0-5v5h5M4 14a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/>',
    "arrow": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    "external": '<path d="M14 3h7v7m0-7L10 14M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/>',
    "send": '<path d="m22 2-7 20-4-9L2 9Zm0 0L11 13"/>',
    "link": '<path d="m10 13 4-4m-6 7-1 1a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0m0 2 1-1a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "pause": '<path d="M8 5v14M16 5v14"/>',
    "play": '<path d="m7 4 14 8-14 8Z"/>',
    "file": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8ZM14 2v6h6M8 13h8M8 17h5"/>',
    "chevron": '<path d="m9 5 7 7-7 7"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    "eye-off": '<path d="m3 3 18 18M10.6 5.1A11 11 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.1 3.9M6.1 6.1A20 20 0 0 0 2 12s3.5 7 10 7a11 11 0 0 0 5.9-1.8M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
}


def icon(name, color="#7C8391", size=20):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{PATHS[name]}</svg>'
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def label(text="", role=None, wrap=False):
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback=None, *, primary=False, glyph=None, ghost=False):
    widget = QPushButton(text)
    if primary:
        widget.setProperty("variant", "primary")
    elif ghost:
        widget.setProperty("variant", "ghost")
    if glyph:
        widget.setIcon(icon(glyph, "#FFFFFF" if primary else MUTED, 16))
        widget.setIconSize(QSize(16, 16))
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if callback:
        widget.clicked.connect(lambda _checked=False: callback())
    return widget


def row(*widgets, spacing=8):
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return box


class Value:
    """Read and update a single displayed value from the application controller."""

    def __init__(self, widget):
        self.widget = widget

    def get(self):
        if isinstance(self.widget, QComboBox):
            return self.widget.currentText()
        if isinstance(self.widget, QCheckBox):
            return self.widget.isChecked()
        return self.widget.text()

    def set(self, value):
        if isinstance(self.widget, QComboBox):
            self.widget.setCurrentText(str(value))
        elif isinstance(self.widget, QCheckBox):
            self.widget.setChecked(bool(value))
        else:
            self.widget.setText(str(value))
            if isinstance(self.widget, QLabel):
                self.widget.setToolTip(str(value))


class Combo(QComboBox):
    def __init__(self, values=(), *, editable=False):
        super().__init__()
        self.setEditable(editable)
        self.addItems(list(values))
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(5)
        self.setMaxVisibleItems(12)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(100)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = painter.pen()
        pen.setColor(QColor("#8992A2"))
        pen.setWidthF(1.5)
        painter.setPen(pen)
        x, y = self.width() - 16, self.height() // 2
        painter.drawLine(x - 3, y - 1, x, y + 2)
        painter.drawLine(x, y + 2, x + 3, y - 1)
        painter.end()

    def configure(self, *, values):
        current = self.currentText()
        with QSignalBlocker(self):
            self.clear()
            self.addItems(list(values))
            if current in values or self.isEditable():
                self.setCurrentText(current)


class Editor(QPlainTextEdit):
    def __init__(self, placeholder="", *, readonly=False, height=None, quiet=False):
        super().__init__()
        self.setPlaceholderText(placeholder)
        self.setReadOnly(readonly)
        self.setTabChangesFocus(True)
        self.setMinimumHeight(65)
        if height:
            self.setFixedHeight(height)
        if quiet:
            self.setProperty("view", "quiet")

    def edit_modified(self):
        return self.document().isModified()

    def focus_set(self):
        self.setFocus()

    def see(self, _position):
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())


class CheckBox(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            option = QStyleOptionButton()
            self.initStyleOption(option)
            rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = painter.pen()
            pen.setColor(QColor("white"))
            pen.setWidthF(1.7)
            painter.setPen(pen)
            painter.drawLine(rect.left() + 4, rect.top() + 8, rect.left() + 7, rect.top() + 11)
            painter.drawLine(rect.left() + 7, rect.top() + 11, rect.left() + 12, rect.top() + 5)
            painter.end()


def text_value(widget):
    return widget.toPlainText()


def set_text(widget, text, *, readonly=False):
    if text_value(widget) != (text or ""):
        widget.setPlainText(text or "")
    widget.document().setModified(False)


class PillDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        clean = QStyleOptionViewItem(option)
        self.initStyleOption(clean, index)
        text = clean.text
        clean.text = ""
        style = clean.widget.style() if clean.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, clean, painter, clean.widget)
        foreground, background = "#707B8E", "#F0F3F7"
        if text == "已投递":
            foreground, background = "#218269", "#E9F5F0"
        elif text in {"待处理", "已评分"}:
            foreground, background = "#3477D4", "#EAF2FF"
        elif text == "失败":
            foreground, background = "#C06464", "#FBEFEF"
        width = min(option.fontMetrics.horizontalAdvance(text) + 18, option.rect.width() - 12)
        rect = QRectF(option.rect.x() + 9, option.rect.center().y() - 11, max(0, width), 23)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(rect, 5, 5)
        painter.setPen(QColor(foreground))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class DataTable(QTableWidget):
    def __init__(self, columns, *, extended=False, empty="暂无记录"):
        super().__init__(0, len(columns))
        self.setHorizontalHeaderLabels([title for title, _width in columns])
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(47)
        self.setShowGrid(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if extended else QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(False)
        self.setWordWrap(False)
        self.setMouseTracking(True)
        self.setMinimumHeight(110)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.horizontalHeader().setMinimumSectionSize(50)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.horizontalHeader().setHighlightSections(False)
        for i, (_title, width) in enumerate(columns):
            self.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch if width == 0 else QHeaderView.ResizeMode.Interactive)
            if width:
                self.setColumnWidth(i, width)
        self.empty_label = label(empty, wrap=True)
        self.empty_label.setObjectName("EmptyState")
        self.empty_label.setParent(self.viewport())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.empty_label.setGeometry(self.viewport().rect().adjusted(24, 12, -24, -12))

    def selection(self):
        return [str(self.item(index.row(), 0).data(Qt.ItemDataRole.UserRole)) for index in sorted(self.selectionModel().selectedRows(), key=lambda index: index.row())]

    def selection_set(self, *identifiers):
        wanted = set(map(str, identifiers))
        self.clearSelection()
        for i in range(self.rowCount()):
            if str(self.item(i, 0).data(Qt.ItemDataRole.UserRole)) in wanted:
                for j in range(self.columnCount()):
                    self.item(i, j).setSelected(True)

    def exists(self, identifier):
        return any(str(self.item(i, 0).data(Qt.ItemDataRole.UserRole)) == str(identifier) for i in range(self.rowCount()))


def populate(tree, rows):
    rows = [(str(key), tuple(values)) for key, values in rows]
    selected = tree.selection()
    previous = [(str(tree.item(i, 0).data(Qt.ItemDataRole.UserRole)), tuple(tree.item(i, j).text() for j in range(tree.columnCount()))) for i in range(tree.rowCount())]
    rendered = [(key, tuple("" if v is None else str(v) for v in values)) for key, values in rows]
    if previous == rendered:
        return
    scroll = tree.verticalScrollBar().value()
    with QSignalBlocker(tree):
        tree.setRowCount(len(rows))
        for i, (key, values) in enumerate(rows):
            for j, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                item.setData(Qt.ItemDataRole.UserRole, key)
                item.setToolTip(item.text())
                if j == 0:
                    font = QFont(tree.font())
                    font.setWeight(QFont.Weight.Medium)
                    item.setFont(font)
                tree.setItem(i, j, item)
        tree.selection_set(*selected)
    tree.empty_label.setVisible(not rows)
    tree.verticalScrollBar().setValue(scroll)


class Card(QFrame):
    def __init__(self, title=None, description=None, *, padding=20):
        super().__init__()
        self.setObjectName("Card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(padding, padding, padding, padding)
        self.box.setSpacing(12)
        if title:
            self.box.addWidget(label(title, "section"))
        if description:
            self.box.addWidget(label(description, "muted", True))


DELIVERY_SOURCES = {"按简历方向搜索": "direction", "BOSS 推荐": "boss_recommend"}


class DesktopView(QMainWindow):
    PAGE_META = (
        ("求职方案", "从你的经历出发，找到下一份合适的工作。", "plan"),
        ("岗位与投递", "选择岗位来源，逐条阅读职位介绍，匹配后自动投递。", "jobs"),
        ("招聘沟通", "集中查看招聘方消息，准备并发送回复。", "chat"),
        ("模型与设置", "配置模型、投递规则和沟通自动化。", "settings"),
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("BOSS 智能求职助手")
        self.setWindowIcon(icon("briefcase", BLUE, 32))
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1280, screen.width() - 48), min(850, screen.height() - 48))
        self.setMinimumSize(min(1060, screen.width() - 48), min(700, screen.height() - 48))
        self.move(screen.center() - self.rect().center())
        self.setStyleSheet(STYLE)
        shell = QWidget()
        self.setCentralWidget(shell)
        outer = QHBoxLayout(shell)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._sidebar(outer)
        workspace = QWidget()
        workspace.setObjectName("Workspace")
        main = QVBoxLayout(workspace)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        outer.addWidget(workspace, 1)
        self._topbar(main)
        self.tabs = QStackedWidget()
        main.addWidget(self.tabs, 1)
        self.career_tab = self._page(0, self.build_career)
        self.jobs_tab = self._page(1, self.build_jobs)
        self.chat_tab = self._page(2, self.build_chat)
        self.settings_tab = self._page(3, self.build_settings)
        footer = QFrame()
        footer.setObjectName("Footer")
        footer.setFixedHeight(35)
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(28, 0, 28, 0)
        status = label("正在打开本机数据…", "muted")
        status.setMinimumWidth(0)
        status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice = Value(status)
        foot.addWidget(status, 1)
        foot.addWidget(label("本地工作空间", "caption"))
        main.addWidget(footer)
        self.tabs.currentChanged.connect(self._page_changed)
        self._page_changed(0)

    def _sidebar(self, outer):
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(202)
        box = QVBoxLayout(side)
        box.setContentsMargins(14, 25, 14, 16)
        box.setSpacing(6)
        mark = label()
        mark.setPixmap(icon("briefcase", BLUE, 28).pixmap(28, 28))
        mark.setFixedSize(34, 38)
        brand_text = QWidget()
        brand = QVBoxLayout(brand_text)
        brand.setContentsMargins(0, 0, 0, 0)
        brand.setSpacing(2)
        brand.addWidget(label("求职助手", "brand"))
        brand.addWidget(label("BOSS · 个人工作空间", "caption"))
        box.addWidget(row(mark, brand_text, spacing=11))
        box.addSpacing(29)
        box.addWidget(label("  工作空间", "caption"))
        box.addSpacing(4)
        self.nav_buttons = []
        self.nav_group = QButtonGroup(self)
        for i, (title, _subtitle, glyph) in enumerate(self.PAGE_META):
            if i == 3:
                box.addSpacing(15)
            nav = button("  " + title)
            nav.setProperty("variant", "nav")
            nav.setCheckable(True)
            self.nav_group.addButton(nav, i)
            nav.setFixedHeight(44)
            nav.setIcon(icon(glyph, MUTED, 20))
            nav.setIconSize(QSize(20, 20))
            nav.clicked.connect(lambda _checked=False, index=i: self.tabs.setCurrentIndex(index))
            self.nav_buttons.append(nav)
            box.addWidget(nav)
        box.addStretch()
        connection = QFrame()
        connection.setObjectName("Connection")
        connect_box = QVBoxLayout(connection)
        connect_box.setContentsMargins(13, 14, 13, 14)
        connect_box.setSpacing(8)
        connect_box.addWidget(label("BOSS 账号", "section"))
        self.session_dot = label("●")
        self.session_dot.setFixedWidth(10)
        self.session_dot.setStyleSheet("color: #A7AFBD; font-size: 10px;")
        self.session_text = label("正在检查连接", "muted", True)
        self.session = Value(self.session_text)
        connect_box.addWidget(row(self.session_dot, self.session_text, spacing=6))
        box.addWidget(connection)
        box.addSpacing(4)
        self.login_button = button("启动并登录", self.login, primary=True, glyph="play")
        box.addWidget(self.login_button)
        website = button("复制 BOSS 官网链接", self.open_website, ghost=True, glyph="external")
        box.addWidget(website)
        outer.addWidget(side)

    def _topbar(self, main):
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(68)
        top = QHBoxLayout(bar)
        top.setContentsMargins(28, 0, 28, 0)
        self.breadcrumb = label("求职方案", "section")
        top.addWidget(self.breadcrumb)
        top.addStretch()
        stat = label("今日投递  0    ·    活跃会话  0", "muted")
        self.counts = Value(stat)
        top.addWidget(stat)
        top.addSpacing(14)
        menu_button = button("连接操作", glyph="link", ghost=True)
        menu = QMenu(menu_button)
        menu.addAction(icon("refresh", MUTED, 16), "检查登录状态", self.load_session)
        menu.addAction(icon("link", MUTED, 16), "后台登录画面", self.show_login_preview)
        menu.addAction(icon("link", MUTED, 16), "后台沟通画面", self.show_chat_preview)
        menu.addAction(icon("pause", MUTED, 16), "停止助手", self.stop_browser)
        menu_button.setMenu(menu)
        top.addWidget(menu_button)
        main.addWidget(bar)

    def _page(self, index, build):
        page = QWidget()
        page.setObjectName("Page")
        box = QVBoxLayout(page)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(22)
        heading = QWidget()
        head = QVBoxLayout(heading)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        title, subtitle, _glyph = self.PAGE_META[index]
        head.addWidget(label(title, "title"))
        head.addWidget(label(subtitle, "muted"))
        box.addWidget(heading)
        build(box)
        self.tabs.addWidget(page)
        return page

    def _page_changed(self, index):
        self.breadcrumb.setText(self.PAGE_META[index][0])
        for i, nav in enumerate(self.nav_buttons):
            nav.setChecked(i == index)
            nav.setIcon(icon(self.PAGE_META[i][2], BLUE if i == index else MUTED, 20))
        self.tab_changed()

    @staticmethod
    def _field(parent, title, control, description=None):
        parent.addWidget(label(title))
        parent.addWidget(control)
        if description:
            parent.addWidget(label(description, "muted", True))

    def build_career(self, page):
        columns = QHBoxLayout()
        columns.setSpacing(20)
        left_panel = QWidget()
        left = QVBoxLayout(left_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(18)
        materials = Card(padding=18)
        materials.setMinimumHeight(275)
        resume_header = row(label("个人简历", "section"), None, button("导入简历", self.import_resume, glyph="upload"))
        materials.box.addWidget(resume_header)
        self.resume_status = Value(label("导入文件或直接粘贴简历正文", "muted"))
        materials.box.addWidget(self.resume_status.widget)
        self.resume = Editor("在这里粘贴你的简历正文，或导入 PDF、DOCX、TXT、MD 文件。")
        self.resume.setMinimumHeight(110)
        materials.box.addWidget(self.resume, 1)
        self.analyze_button = button("分析适合的岗位", self.recommend, primary=True, glyph="spark")
        materials.box.addWidget(row(label("基于简历与求职偏好分析", "caption"), None, button("保存正文", self.save_resume, ghost=True), self.analyze_button))
        left.addWidget(materials, 5)
        recommendations = Card(padding=18)
        recommendations.setMinimumHeight(310)
        self.recommendation_label = Value(label("等待分析", "badge"))
        recommendations.box.addWidget(row(label("推荐方向", "section"), None, self.recommendation_label.widget))
        self.role_tree = DataTable((("岗位方向", 0), ("建议分", 78)), empty="还没有推荐方向\n导入简历后，点击「分析适合的岗位」")
        self.role_tree.setMinimumHeight(115)
        self.role_tree.itemSelectionChanged.connect(self.show_role)
        recommendations.box.addWidget(self.role_tree, 3)
        self.role_details = Editor("选择一个方向，查看推荐理由与简历依据。", readonly=True, quiet=True)
        self.role_details.setMinimumHeight(70)
        self.role_details.setMaximumHeight(125)
        recommendations.box.addWidget(self.role_details, 2)
        recommendations.box.addWidget(label("方向供参考；投递时会自动分析简历与偏好。", "caption"))
        left.addWidget(recommendations, 6)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setMinimumWidth(425)
        left_scroll.setWidget(left_panel)
        columns.addWidget(left_scroll, 3)
        plan = Card(padding=18)
        plan.setMinimumWidth(280)
        plan.setMaximumWidth(330)
        plan.box.addWidget(label("求职偏好", "section"))
        plan.box.addWidget(label("写下你对下一份工作的要求。", "muted", True))
        self.preferences = Editor("例如：期望月薪 15–20K，希望做 AI 应用开发，不接受长期出差。\n\n不确定的条件可以留空。")
        self.preferences.setMinimumHeight(170)
        plan.box.addWidget(self.preferences, 1)
        plan.box.addWidget(label("可填写薪资、行业、工作方式，以及接受或拒绝的条件。", "muted", True))
        self.save_preferences_button = button("保存求职偏好", self.save_preferences, primary=True, glyph="check")
        plan.box.addWidget(self.save_preferences_button)
        plan.box.addSpacing(8)
        plan.box.addWidget(label("准备好后，在「岗位与投递」选择地区并开始投递。", "caption", True))
        plan.box.addWidget(button("前往岗位与投递", lambda: self.tabs.setCurrentWidget(self.jobs_tab), glyph="arrow"))
        columns.addWidget(plan, 2)
        page.addLayout(columns, 1)

    def build_jobs(self, page):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 0, 8, 0)
        content.setSpacing(18)
        card = Card(padding=18)
        self.job_source_select = Combo(DELIVERY_SOURCES)
        self.job_source_select.setMinimumWidth(190)
        self.job_source = Value(self.job_source_select)
        self.job_city_select = Combo(("全国",))
        self.job_city_select.setMaximumWidth(130)
        self.job_city = Value(self.job_city_select)
        filters = Combo(("本次结果", "全部岗位", "已投递", "已跳过", "失败"))
        self.job_filter = Value(filters)
        filters.setMaximumWidth(130)
        filters.activated.connect(lambda _index: self.load_jobs())
        self.start_delivery_button = button("开始投递", self.start_delivery, primary=True, glyph="send")
        self.stop_delivery_button = button("停止投递", self.stop_delivery, glyph="pause")
        self.stop_delivery_button.setEnabled(False)
        card.box.addWidget(row(label("岗位来源"), self.job_source_select, label("投递地区"), self.job_city_select, None))
        toolbar = row(self.start_delivery_button, self.stop_delivery_button, None, filters, button("刷新", self.load_jobs, glyph="refresh", ghost=True))
        card.box.addWidget(toolbar)
        self.delivery_directions = Value(label("岗位方向根据已保存的简历自动确定。", "muted", True))
        self.delivery_progress = Value(label("选择岗位来源后点击「开始投递」，每处理完一条显示一条结果。", "muted", True))
        card.box.addWidget(self.delivery_directions.widget)
        card.box.addWidget(self.delivery_progress.widget)
        self.job_tree = DataTable((("岗位名称", 0), ("公司", 0), ("城市", 80), ("薪资", 110), ("匹配分", 75), ("结果", 90)), empty="还没有本轮投递结果\n选好岗位来源后点击「开始投递」，助手会根据简历自动筛选。")
        self.job_tree.setItemDelegateForColumn(5, PillDelegate(self.job_tree))
        self.job_tree.setMinimumHeight(128)
        self.job_tree.verticalHeader().setDefaultSectionSize(54)
        self.job_tree.itemSelectionChanged.connect(self.show_job)
        card.box.addWidget(self.job_tree, 1)
        card.box.addWidget(row(label("完成一条，更新一条；不匹配的岗位会显示跳过原因。", "caption"), None, button("复制原页链接", self.open_job, glyph="external")))
        content.addWidget(card, 3)
        detail = Card(padding=18)
        detail.box.addWidget(label("岗位详情", "section"))
        self.job_details = Editor("选择一个岗位，在这里查看职位描述。", readonly=True, quiet=True)
        self.job_details.setMinimumHeight(105)
        detail.box.addWidget(self.job_details, 1)
        content.addWidget(detail, 2)
        scroll.setWidget(body)
        page.addWidget(scroll, 1)
        self.job_source_select.currentTextChanged.connect(self.delivery_source_changed)

    def build_chat(self, page):
        self.chat_monitor_status = Value(label("监控状态：未开始", "badge"))
        self.chat_monitor_status.widget.setWordWrap(True)
        self.chat_monitor_status.widget.setMaximumWidth(400)
        self.start_monitor_button = button("开始监控", lambda: self.monitor("start"), primary=True, glyph="play")
        self.stop_monitor_button = button("停止监控", lambda: self.monitor("stop"), glyph="pause")
        self.stop_monitor_button.setEnabled(False)
        page.addWidget(row(self.chat_monitor_status.widget, None,
                           button("后台沟通画面", self.show_chat_preview, ghost=True, glyph="link"),
                           self.start_monitor_button, self.stop_monitor_button))
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(18)
        contacts = Card(padding=16)
        contacts.setMinimumWidth(245)
        contacts.setMaximumWidth(355)
        contacts.box.addWidget(row(label("会话列表", "section"), None, button("刷新", self.load_chats, ghost=True, glyph="refresh")))
        self.chat_tree = DataTable((("招聘方", 90), ("岗位 / 公司", 0)), empty="暂无招聘方来信\n登录后点击「开始监控」，新消息会显示在这里。")
        self.chat_tree.verticalHeader().setDefaultSectionSize(72)
        self.chat_tree.itemSelectionChanged.connect(self.select_chat)
        contacts.box.addWidget(self.chat_tree, 1)
        split.addWidget(contacts)
        chat = Card(padding=18)
        self.chat_title = Value(label("请选择会话", "section"))
        self.chat_title.widget.setWordWrap(True)
        heading = row(self.chat_title.widget, button("同步消息", self.sync_chat, ghost=True, glyph="refresh"))
        heading.layout().setStretch(0, 1)
        chat.box.addWidget(heading)
        self.chat_job = Value(label("岗位信息待同步", "section", True))
        self.chat_job_meta = Value(label("", "muted", True))
        self.chat_job.widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.chat_job_meta.widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        chat.box.addWidget(self.chat_job.widget)
        chat.box.addWidget(self.chat_job_meta.widget)
        self.transcript = ChatTranscript()
        chat.box.addWidget(self.transcript, 1)
        chat.box.addWidget(row(button("发送简历附件", lambda: self.chat_action("resume", "发送简历附件"), ghost=True, glyph="file"), button("交换微信", lambda: self.chat_action("wechat", "交换微信"), ghost=True), button("交换电话", lambda: self.chat_action("phone", "交换电话"), ghost=True), None, spacing=3))
        self.reply = Editor("输入回复，或先生成一份草稿…", height=90)
        chat.box.addWidget(self.reply)
        chat.box.addWidget(row(label("草稿可编辑后再发送", "caption"), None, button("生成草稿", self.generate_draft, glyph="spark"), button("发送消息", self.send_chat, primary=True, glyph="send")))
        split.addWidget(chat)
        split.setSizes([290, 650])
        page.addWidget(split, 1)

    def build_settings(self, page):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_box = QVBoxLayout(body)
        body_box.setContentsMargins(0, 0, 8, 0)
        body_box.setSpacing(18)
        model = Card("模型连接", "用于分析简历、评估岗位与起草回复。")
        model.setMaximumWidth(850)
        self.api_url = Value(QLineEdit())
        self.api_url.widget.setPlaceholderText("https://api.example.com/v1")
        self.api_model = Value(QLineEdit())
        self.api_model.widget.setPlaceholderText("填写服务商提供的模型名称")
        self.api_key = Value(QLineEdit())
        self.api_key.widget.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.widget.setPlaceholderText("输入 API Key")
        self.api_key_visibility_action = self.api_key.widget.addAction(icon("eye", MUTED, 18), QLineEdit.ActionPosition.TrailingPosition)
        self.api_key_visibility_action.setText("显示 API Key")
        self.api_key_visibility_action.setToolTip("显示 API Key")
        self.api_key_visibility_action.setCheckable(True)
        self.api_key_visibility_action.toggled.connect(self.toggle_api_key_visibility)
        self._field(model.box, "Base URL", self.api_url.widget)
        self._field(model.box, "模型名称", self.api_model.widget)
        self._field(model.box, "API Key", self.api_key.widget)
        self.key_status = Value(label("尚未保存密钥", "muted"))
        model.box.addWidget(self.key_status.widget)
        model.box.addWidget(row(button("保存模型配置", self.save_settings, primary=True, glyph="check"), button("测试连接", self.test_model, glyph="link"), None))
        body_box.addWidget(model)
        rules = Card("投递规则", "控制按简历投递时的筛选门槛和每日数量。")
        rules.setMaximumWidth(850)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(9)
        grid.addWidget(label("最低匹配分（0–100）"), 0, 0)
        grid.addWidget(label(f"每日投递上限（1–{MAX_DAILY_APPLY_LIMIT}）"), 0, 1)
        self.min_score = Value(QLineEdit("70"))
        self.daily_limit = Value(QLineEdit(str(DEFAULT_DAILY_APPLY_LIMIT)))
        grid.addWidget(self.min_score.widget, 1, 0)
        grid.addWidget(self.daily_limit.widget, 1, 1)
        rules.box.addLayout(grid)
        self.save_delivery_settings_button = button("保存投递规则", self.save_delivery_settings, glyph="check")
        rules.box.addWidget(row(self.save_delivery_settings_button, None))
        body_box.addWidget(rules)
        communication = Card("沟通自动化", "监控运行时，按招聘方消息执行已开启的动作。")
        communication.setMaximumWidth(850)
        self.communication_flags = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        for i, (key, title) in enumerate((("auto_send_resume_enabled", "索要时发送简历附件"), ("auto_exchange_wechat_enabled", "请求时交换微信"), ("auto_exchange_phone_enabled", "请求时交换电话"), ("auto_accept_location_enabled", "请求时接受工作地点"))):
            check = CheckBox(title)
            check.setChecked(DEFAULT_SETTINGS.get(key, "false") == "true")
            self.communication_flags[key] = Value(check)
            grid.addWidget(check, i // 2, i % 2)
        communication.box.addLayout(grid)
        attachment = QLineEdit()
        attachment.setPlaceholderText("选填，填写 BOSS 中的完整文件名")
        self.boss_resume_name = Value(attachment)
        self._field(communication.box, "BOSS 简历附件", attachment, "发送的是 BOSS 账号中已上传的附件。")
        self.save_communication_settings_button = button("保存沟通设置", self.save_communication_settings, glyph="check")
        communication.box.addWidget(row(self.save_communication_settings_button, None))
        self.communication_settings_status = Value(label("勾选后需保存，并在「招聘沟通」开始监控。", "muted", True))
        communication.box.addWidget(self.communication_settings_status.widget)
        for control in self.communication_flags.values():
            control.widget.toggled.connect(self.communication_settings_changed)
        attachment.textChanged.connect(self.communication_settings_changed)
        body_box.addWidget(communication)
        monitor = Card("聊天监控", "请在「招聘沟通」页点击开始或停止监控；登录和投递不会自动开始监控。")
        monitor.setMaximumWidth(850)
        self.monitor_status = Value(label("监控状态：未运行", "badge"))
        monitor.box.addWidget(self.monitor_status.widget)
        body_box.addWidget(monitor)
        body_box.addStretch()
        scroll.setWidget(body)
        page.addWidget(scroll, 1)

    def show_session(self, data):
        self.session.set(data.get("message") or "BOSS 会话已连接")
        connected = data.get("logged_in") is True
        busy = data.get("browser_running") and not connected
        color = "#28A07C" if connected else "#E2A047" if busy else "#A7AFBD"
        self.session_dot.setStyleSheet(f"color: {color}; font-size: 10px;")

    def open_website(self):
        QApplication.clipboard().setText("https://www.zhipin.com/")
        self.notice.set("BOSS 官网链接已复制")
