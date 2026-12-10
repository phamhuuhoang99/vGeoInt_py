"""Màn hình bắt đầu (chủ đề Hiện đại): hiện giữa vùng bản đồ khi dự án chưa có lớp nào."""

from pathlib import Path

from qgis.PyQt.QtCore import QEvent, QObject, QSize, Qt
from qgis.PyQt.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout

from vgeoint.app.modern.icons import fluent, icon_for


class StartScreen(QFrame):
    def __init__(self, window, actions: dict, tools: list, recent_provider, open_recent):
        super().__init__(window.map_canvas)
        self.setObjectName("StartScreen")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.recent_provider = recent_provider
        self.open_recent = open_recent
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(10)
        title = QLabel("Bắt đầu với vGeoInt", self)
        title.setObjectName("StartTitle")
        v.addWidget(title)
        sub = QLabel("Mở dữ liệu hoặc dự án để làm việc, hoặc chọn một công cụ hay dùng.", self)
        sub.setObjectName("StartSubtitle")
        v.addWidget(sub)

        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (label, action) in enumerate(actions.items()):
            if action is None:
                continue
            b = QToolButton(self)
            b.setObjectName("StartCard")
            b.setText(label)
            b.setIcon(icon_for(action))
            b.setProperty("_vgAction", action)  # refresh_icons()
            b.setIconSize(QSize(28, 28))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setMinimumSize(132, 84)
            b.clicked.connect(lambda _c=False, a=action: a.trigger())
            grid.addWidget(b, 0, i)
        v.addLayout(grid)

        tools_label = QLabel("Công cụ hay dùng", self)
        tools_label.setObjectName("StartSection")
        v.addWidget(tools_label)
        row = QHBoxLayout()
        row.setSpacing(6)
        for label, action in tools:
            if action is None:
                continue
            b = QPushButton(icon_for(action), label, self)
            b.setProperty("_vgAction", action)
            b.setObjectName("StartChip")
            b.setAutoDefault(False)
            b.clicked.connect(lambda _c=False, a=action: a.trigger())
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        self.recent_label = QLabel("Dự án gần đây", self)
        self.recent_label.setObjectName("StartSection")
        v.addWidget(self.recent_label)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(0)
        v.addLayout(self.recent_box)
        window.map_canvas.installEventFilter(self._filter())

    def _filter(self):
        screen = self

        class F(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.Resize:
                    screen.center()
                return False

        self._f = F(self)
        return self._f

    def refresh_icons(self):
        """Tô lại biểu tượng sau khi đổi sáng/tối."""
        for b in self.findChildren((QToolButton, QPushButton)):
            action = b.property("_vgAction")
            if action is not None:
                b.setIcon(icon_for(action))
        self.refresh_recent()

    def refresh_recent(self):
        while self.recent_box.count():
            item = self.recent_box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        recent = [p for p in self.recent_provider() if Path(p).is_file()][:5]
        self.recent_label.setVisible(bool(recent))
        for path in recent:
            b = QPushButton(fluent("history"), f"{Path(path).name}    —    {Path(path).parent}", self)
            b.setObjectName("StartRecent")
            b.setAutoDefault(False)
            b.setToolTip(path)
            b.clicked.connect(lambda _c=False, p=path: self.open_recent(p))
            self.recent_box.addWidget(b)
        self.adjustSize()
        self.center()

    def center(self):
        parent = self.parentWidget()
        self.adjustSize()
        self.move(max(0, (parent.width() - self.width()) // 2), max(0, (parent.height() - self.height()) // 3))
