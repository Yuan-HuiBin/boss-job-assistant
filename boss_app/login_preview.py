"""按需在助手内查看和操作后台浏览器页面。"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout


class LoginImage(QLabel):
    command = Signal(dict)

    def __init__(self):
        super().__init__("正在读取后台登录画面…")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(640, 400)
        self.original = QPixmap()
        self.down = None

    def set_image(self, data):
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            self.original = pixmap
            self.render_image()

    def render_image(self):
        if not self.original.isNull():
            self.setPixmap(self.original.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.render_image()

    def page_position(self, point):
        pixmap = self.pixmap()
        if self.original.isNull() or pixmap is None or pixmap.isNull():
            return None
        left, top = (self.width() - pixmap.width()) / 2, (self.height() - pixmap.height()) / 2
        x, y = point.x() - left, point.y() - top
        if not 0 <= x < pixmap.width() or not 0 <= y < pixmap.height():
            return None
        return {"x": x * self.original.width() / pixmap.width(),
                "y": y * self.original.height() / pixmap.height()}

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.down = self.page_position(event.position())

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        start, self.down = self.down, None
        end = self.page_position(event.position())
        if start and end:
            dragged = abs(start["x"] - end["x"]) + abs(start["y"] - end["y"]) > 6
            self.command.emit({"action": "drag", **start, "end_x": end["x"], "end_y": end["y"]}
                              if dragged else {"action": "click", **end})


class LoginPreview(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.target = "main"
        self.close_after_login = False
        self.setWindowTitle("BOSS 后台登录")
        self.resize(1000, 730)
        layout = QVBoxLayout(self)
        caption = QLabel("可点击下方画面、输入文字或手动处理验证。需要登录时，用 BOSS 直聘 App 扫码并确认。")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        self.image = LoginImage()
        self.image.command.connect(self.send_command)
        layout.addWidget(self.image, 1)
        self.hint = QLabel("浏览器在后台运行")
        layout.addWidget(self.hint)
        row = QHBoxLayout()
        self.text = QLineEdit()
        self.text.setPlaceholderText("先点击画面中的输入框，再输入文字")
        self.text.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.text.returnPressed.connect(self.send_text)
        row.addWidget(self.text, 1)
        for title, callback in (
            ("输入", self.send_text),
            ("Tab", lambda: self.send_command({"action": "key", "key": "Tab"})),
            ("退格", lambda: self.send_command({"action": "key", "key": "Backspace"})),
            ("回车", lambda: self.send_command({"action": "key", "key": "Enter"})),
            ("刷新画面", self.refresh),
        ):
            control = QPushButton(title)
            control.clicked.connect(callback)
            row.addWidget(control)
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)

    def send_text(self):
        text = self.text.text()
        if text and "login-input" not in self.owner.pending:
            self.send_command({"action": "text", "text": text})
            self.text.clear()

    def send_command(self, payload):
        if "login-input" in self.owner.pending:
            return
        self.owner.request("login-input", "POST", "/api/system/browser-input", lambda _: self.refresh(),
                           json={**payload, "target": self.target})

    def show_target(self, target, *, close_after_login=False):
        self.target = target
        self.close_after_login = close_after_login
        self.setWindowTitle("BOSS 后台沟通" if target == "chat" else "BOSS 后台登录")
        self.image.clear()
        self.image.original = QPixmap()
        self.text.clear()
        self.hint.setText("正在读取后台画面…")
        self.show()
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        self.image.clear()
        self.image.original = QPixmap()
        self.text.clear()
        super().hideEvent(event)

    def refresh(self):
        if self.isVisible():
            target = self.target
            self.owner.request("login-preview", "GET", f"/api/system/browser-preview?target={target}",
                               lambda data: self.received(data, target=target))
            if target == "main":
                self.owner.load_session()
            else:
                self.owner.request("login-page-session", "GET", "/api/system/session?target=chat",
                                   lambda data: self.session_changed(data, target=target))

    def received(self, data, *, target="main"):
        if self.isVisible() and target == self.target:
            self.image.set_image(data["image"])

    def session_changed(self, data, *, target="main"):
        if self.isVisible() and target == self.target:
            self.hint.setText(data.get("message", ""))
            if self.close_after_login and data.get("logged_in") is True:
                self.close()
