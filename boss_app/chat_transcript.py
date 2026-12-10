"""Native, selectable chat bubbles for the desktop conversation history."""

from datetime import datetime, timezone

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget


def _display_time(value, *, database_utc=False):
    value = (value or "").strip()
    if not value:
        return ""
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        # BOSS also supplies local labels such as “昨天 15:15” or “10:57”.
        return value
    if timestamp.tzinfo is None:
        if not database_utc:
            return value
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")


class MessageText(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

    def minimumSizeHint(self):
        # A long URL or code token must wrap instead of widening the conversation.
        return QSize(0, super().minimumSizeHint().height())


class ChatTranscript(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("ChatTranscript")
        self.setAccessibleName("沟通记录：招聘方在左，我在右")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumHeight(100)
        self.body = QWidget()
        self.body.setObjectName("ChatHistory")
        self.box = QVBoxLayout(self.body)
        self.box.setContentsMargins(16, 16, 16, 16)
        self.box.setSpacing(12)
        self.box.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.body)
        self._entries = None
        self._bubbles = []
        self._scroll_value = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.timeout.connect(self._restore_scroll)
        self.clear()

    def clear(self):
        self._scroll_timer.stop()
        self._remove_rows()
        self._entries = None
        empty = MessageText("选择左侧会话，查看沟通记录。")
        empty.setObjectName("ChatEmptyState")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.box.addWidget(empty)

    def _remove_rows(self):
        self._bubbles.clear()
        while self.box.count():
            item = self.box.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def set_messages(self, messages, actions=()):
        entries = []
        for msg in messages:
            sender = "me" if msg.get("sender") == "me" else "hr"
            # created_at records cache insertion, often for an entire history at once.
            when = _display_time(msg.get("sent_at")) or "时间未提供"
            caption = " · ".join(filter(None, ("我" if sender == "me" else "招聘方", when)))
            entries.append((sender, caption, msg.get("content") or ""))
        action_names = {"resume": "简历附件", "wechat": "微信交换", "phone": "电话交换", "location": "工作地点"}
        for action in actions:
            status = "已接受" if action["status"] == "accepted" else "已提交" if action["status"] == "request_sent" else "结果待核查" if action["status"] == "unconfirmed" else "正在处理"
            caption = " · ".join(filter(None, ("助手操作", _display_time(action.get("updated_at"), database_utc=True))))
            name = action["action"].split(":", 1)[0]
            entries.append(("assistant", caption, f"{action_names.get(name, name)}：{status}"))
        entries = tuple(entries)
        if entries == self._entries:
            return
        bar = self.verticalScrollBar()
        self._scroll_value = None if self._entries is None or bar.maximum() - bar.value() <= 24 else bar.value()
        self._remove_rows()
        self._entries = entries
        if not entries:
            empty = MessageText("暂无消息")
            empty.setObjectName("ChatEmptyState")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.box.addWidget(empty)
        for sender, caption, content in entries:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            bubble = QFrame()
            bubble.setObjectName("ChatActionNote" if sender == "assistant" else "ChatBubble")
            bubble.setProperty("sender", sender)
            bubble.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
            box = QVBoxLayout(bubble)
            box.setContentsMargins(12, 9, 12, 11)
            box.setSpacing(5)
            heading = MessageText(caption)
            heading.setObjectName("ChatMessageCaption")
            heading.setAlignment(Qt.AlignmentFlag.AlignRight if sender == "me" else Qt.AlignmentFlag.AlignCenter if sender == "assistant" else Qt.AlignmentFlag.AlignLeft)
            box.addWidget(heading)
            text = MessageText(content)
            text.setObjectName("ChatMessageText")
            if sender == "assistant":
                text.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(text)
            if sender in {"me", "assistant"}:
                layout.addStretch(1)
            layout.addWidget(bubble)
            if sender != "me":
                layout.addStretch(1)
            self._bubbles.append(bubble)
            self.box.addWidget(row)
        self._resize_bubbles()
        self._scroll_timer.start(0)

    def _resize_bubbles(self):
        width = max(100, int((self.viewport().width() - 32) * 0.76))
        for bubble in self._bubbles:
            bubble.ensurePolished()
            natural = max((max((label.fontMetrics().horizontalAdvance(line) for line in label.text().splitlines()), default=0)
                           for label in bubble.findChildren(MessageText)), default=0) + 26
            bubble.setFixedWidth(min(width, max(80, natural)))
            height = bubble.heightForWidth(bubble.width())
            bubble.setFixedHeight(height if height >= 0 else bubble.sizeHint().height())
            bubble.parentWidget().setFixedHeight(bubble.height())
        self.box.invalidate()
        self.box.activate()

    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        if not self._scroll_timer.isActive():
            self._scroll_value = None if bar.maximum() - bar.value() <= 24 else bar.value()
        super().resizeEvent(event)
        self._resize_bubbles()
        self._scroll_timer.start(0)

    def _restore_scroll(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum() if self._scroll_value is None else self._scroll_value)

    def toPlainText(self):
        return "\n\n".join(f"{caption}\n{content}" for _sender, caption, content in self._entries or ())
