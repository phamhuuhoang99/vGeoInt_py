"""Port of MediaInputWidget.cpp."""

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QDir, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QCursor, QIcon, QImage, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QFileDialog,
    QLineEdit,
    QListView,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QWidget,
)

from vgeoint.catalog.explorer import show_in_explorer
from vgeoint.common.ui import load_ui_class
from vgeoint.engine import context
from vgeoint.engine.defines import USER, green
from vgeoint.engine.drive_searching import DriveSearching
from vgeoint.engine.entities import (
    Aircraft,
    BObjectAbstract,
    Document,
    Image,
    Rocket,
    Ship,
    Tank,
    Video,
    exec_query,
)

Ui_MediaInputWidget = load_ui_class("engine", "MediaInputWidget")

USER_ROLE = Qt.ItemDataRole.UserRole
CHANGED_NOTICE = "Nhấn xác nhận để lưu thay đổi"


def _files_in(folder: str) -> list[str]:
    d = QDir(folder)
    d.setFilter(QDir.Filter.Files | QDir.Filter.NoDotAndDotDot | QDir.Filter.NoSymLinks)
    return d.entryList()


class MediaInputWidget(QWidget, Ui_MediaInputWidget):
    view_image = pyqtSignal(str)
    view_video = pyqtSignal(str)
    view_document = pyqtSignal(str)
    # Only when browsing
    image_position = pyqtSignal(int, int)  # of the image shown, and how many there are
    no_image = pyqtSignal(str)  # why

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        for w in (self.attribScroll.viewport(), self.attribScrollContents):
            w.setAutoFillBackground(False)  # the colour of the tab, as before it could scroll
        self.m_browsing = False
        self.m_detail = True
        self.m_changed = False
        self.m_ido = ""
        self.m_name = ""
        self.m_note = ""
        self.m_code = ""
        self.m_images: list[Image] = []
        self.m_videos: list[Video] = []
        self.m_documents: list[Document] = []
        self.set_detail(True)
        self.m_attrib_tab = self.attribTab
        self.viewBtn.setVisible(False)
        self.imageLwg.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        for lwg in (self.videoLwg, self.docLwg):
            lwg.setIconSize(QSize(32, 32))
            lwg.setGridSize(QSize(40, 40))
        self.create_connections()
        DriveSearching.read_registered_disk_label()

    def clear(self, *_):
        """No object: nothing of the last one is left to be saved."""
        self.m_ido = self.m_name = self.m_note = self.m_code = ""
        self.m_images, self.m_videos, self.m_documents = [], [], []
        self.m_changed = False
        self.set_notice("")
        self.set_title("Chi tiết đối tượng")
        self.set_note("")
        self.set_images([])
        self.set_videos([])
        self.set_documents([])
        for cls, widget in (
            (Aircraft, self.mbaWidget), (Tank, self.xetWidget), (Rocket, self.ttlWidget), (Ship, self.tauWidget),
        ):
            widget.view(cls())

    def set_enabled_controls(self, value):
        for w in (self.mbaWidget, self.xetWidget, self.ttlWidget, self.tauWidget):
            w.setEnabled(bool(value))

    def set_view_btn_visible(self, value: bool):
        self.viewBtn.setVisible(value)

    def set_mode(self, mode: int):
        if mode != USER:
            return
        self.set_detail(False)
        for btn in (self.loadFromFolderBtn, self.addBtn, self.removeBtn, self.applyBtn, self.cancelBtn):
            btn.setVisible(False)
        for lwg, signal in ((self.imageLwg, self.view_image), (self.videoLwg, self.view_video), (self.docLwg, self.view_document)):
            lwg.itemDoubleClicked.connect(lambda item, s=signal: item and s.emit(item.toolTip()))

    def set_browsing(self):
        """For the page where objects are looked for: nothing can be changed, and what is selected is shown at once."""
        self.m_browsing = True
        self.set_mode(USER)
        font = self.titleLbl.font()
        font.setPointSize(13)
        self.titleLbl.setFont(font)
        self.titleLbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notePte.setReadOnly(True)
        # Read only, not disabled: grey values are hard to read, and cannot be copied
        for widget in (self.mbaWidget, self.xetWidget, self.ttlWidget, self.tauWidget):
            for w in widget.findChildren(QLineEdit) + widget.findChildren(QAbstractSpinBox):
                w.setReadOnly(True)
                w.setEnabled(True)
                w.setFrame(False)
                if isinstance(w, QAbstractSpinBox):
                    w.setMinimum(0)
                    w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
                    w.setSpecialValueText("—")  # 0: not filled in
                else:
                    w.setPlaceholderText("—")
        for lwg in (self.videoLwg, self.docLwg):
            lwg.setGridSize(QSize())
            lwg.setSpacing(2)
        self.viewBtn.setText("Mở")
        self.gotoBtn.setText("Mở thư mục")
        self.gotoBtn.setToolTip("Mở thư mục chứa tệp đang chọn")
        self.imageLwg.currentItemChanged.connect(lambda *_: self._image_selected())
        self.imageLwg.itemClicked.connect(lambda *_: self._image_selected())
        self.tabWidget.currentChanged.connect(self._update_buttons)
        for lwg in (self.imageLwg, self.videoLwg, self.docLwg):
            lwg.currentItemChanged.connect(self._update_buttons)
        self._update_buttons()

    def _update_buttons(self, *_):
        """Only the buttons that do something for the open tab."""
        lwg = self._current_list()
        selected = lwg is not None and lwg.currentItem() is not None
        self.gotoBtn.setVisible(lwg is not None)
        self.gotoBtn.setEnabled(selected)
        self.viewBtn.setVisible(lwg in (self.videoLwg, self.docLwg))  # an image is shown already
        self.viewBtn.setEnabled(selected)

    def _image_selected(self):
        item = self.imageLwg.currentItem()
        if item is not None:
            self.view_image.emit(item.toolTip())
            self.image_position.emit(self.imageLwg.row(item), self.imageLwg.count())

    def step_image(self, step: int):
        row = self.imageLwg.currentRow() + step
        if 0 <= row < self.imageLwg.count():
            self.imageLwg.setCurrentRow(row)

    def _show_first_image(self):
        if self.imageLwg.count():
            self.imageLwg.setCurrentRow(0)
        else:
            self.no_image.emit(f"“{self.m_name}” chưa có ảnh.")
        for lwg in (self.videoLwg, self.docLwg):
            lwg.setCurrentRow(0)
        self._update_buttons()

    def set_detail(self, detail: bool):
        self.m_detail = detail
        if self.m_detail:
            self.imageLwg.setViewMode(QListView.ViewMode.ListMode)
            self.imageLwg.setIconSize(QSize(32, 32))
            self.imageLwg.setGridSize(QSize(40, 40))
        else:
            self.imageLwg.setViewMode(QListView.ViewMode.IconMode)
            self.imageLwg.setIconSize(QSize(80, 80))
            self.imageLwg.setGridSize(QSize(100, 100))

    def _update_tab_star(self, tab, filled: bool, text: str):
        if self.m_browsing:
            lwg = {self.imageTab: self.imageLwg, self.videoTab: self.videoLwg, self.docTab: self.docLwg}.get(tab)
            count = f" ({lwg.count()})" if lwg is not None else " •" if filled else ""
            self.tabWidget.setTabText(self.tabWidget.indexOf(tab), text + count)
            return
        self.tabWidget.setTabText(self.tabWidget.indexOf(tab), ("*" if filled else "") + text)

    def _set_media(self, lwg, medias, icon_for):
        if self.m_browsing:  # nothing is selected in between
            lwg.setCurrentItem(None)
        lwg.clear()
        label = DriveSearching.drive_label()
        for m in medias:
            path = label + m.path_without_label()
            item = QListWidgetItem(icon_for(m), path.replace("\\", "/").rsplit("/", 1)[-1] if self.m_browsing else path, lwg)
            item.setData(USER_ROLE, m.ido())
            item.setToolTip(path)

    def set_images(self, images: list[Image]):
        def icon(img):
            qimg = Image.image_from_base64(img.thumbnail())
            scaled = qimg.scaled(80, 80, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            return QIcon(QPixmap.fromImage(scaled))

        self._set_media(self.imageLwg, images, icon)
        self._update_tab_star(self.imageTab, self.imageLwg.count() > 0, "Hình ảnh")

    def set_videos(self, videos: list[Video]):
        self._set_media(self.videoLwg, videos, lambda _v: QIcon(":/myicon/Video.svg"))
        self._update_tab_star(self.videoTab, self.videoLwg.count() > 0, "Video")

    def set_documents(self, documents: list[Document]):
        self._set_media(self.docLwg, documents, lambda _d: QIcon(":/myicon/Document.svg"))
        self._update_tab_star(self.docTab, self.docLwg.count() > 0, "Tài liệu")

    def set_note(self, note: str):
        self.notePte.setPlainText(note)
        self._update_tab_star(self.noteTab, bool(note), "Ghi chú")

    def set_notice(self, notice: str):
        self.noticeLbl.setText(notice)

    def set_title(self, title: str):
        self.titleLbl.setText(title)

    def view_media(self, ido: str):
        self.m_changed = False
        self.set_notice("")

        self.m_ido = ido
        self.m_code = ido[:3]
        if self.m_code not in ("MBA", "XET", "TTL", "TAU"):  # airports, bases... have no attributes either
            self.tabWidget.removeTab(self.tabWidget.indexOf(self.m_attrib_tab))
            self.view_object(ido)
            return
        # C++ chèn lại tab mỗi lần gọi; chỉ chèn khi chưa có để không bị trùng tab
        if self.tabWidget.indexOf(self.m_attrib_tab) < 0:
            self.tabWidget.insertTab(0, self.m_attrib_tab, "Thuộc tính")
        if self.m_code == "MBA":
            self.view_aircraft(ido)
        elif self.m_code == "XET":
            self.view_tank(ido)
        elif self.m_code == "TTL":
            self.view_rocket(ido)
        elif self.m_code == "TAU":
            self.view_ship(ido)

    def show_blank(self, code: str):
        """No object yet: the empty attributes of this kind of object."""
        self.clear()
        self.m_code = code
        if self.tabWidget.indexOf(self.m_attrib_tab) < 0:
            self.tabWidget.insertTab(0, self.m_attrib_tab, "Thuộc tính")
        pages = {"MBA": self.mbaPage, "XET": self.xetPage, "TTL": self.ttlPage, "TAU": self.tauPage}
        self.stackedWidget.setCurrentWidget(pages[code])
        self.tabWidget.setCurrentWidget(self.m_attrib_tab)

    def images(self) -> list[Image]:
        imgs = []
        for i in range(self.imageLwg.count()):
            item = self.imageLwg.item(i)
            id_ = int(item.data(USER_ROLE) or 0)
            if id_ > 0:
                imgs.append(Image(id_, item.text()))
                continue
            img = QImage()
            if img.load(item.text()):
                imgs.append(Image(id_, item.text(), Image.base64_from_image(img)))
            else:
                QMessageBox.warning(None, "Lưu hình ảnh", f"Hình ảnh bị bỏ qua vì không thể đọc: {item.text()}")
        return imgs

    def videos(self) -> list[Video]:
        return [
            Video(int(self.videoLwg.item(i).data(USER_ROLE) or 0), self.videoLwg.item(i).text())
            for i in range(self.videoLwg.count())
        ]

    def documents(self) -> list[Document]:
        return [
            Document(int(self.docLwg.item(i).data(USER_ROLE) or 0), self.docLwg.item(i).text())
            for i in range(self.docLwg.count())
        ]

    def add(self, *_):
        # Kiểm tra tab nào đang focus
        widget = self.tabWidget.currentWidget()
        if widget is self.imageTab:
            for file_name in QFileDialog.getOpenFileNames(self, "Chọn ảnh")[0]:
                self.add_image(file_name)
        elif widget is self.videoTab:
            for file_name in QFileDialog.getOpenFileNames(self, "Chọn video")[0]:
                self.add_video(file_name)
        elif widget is self.docTab:
            for file_name in QFileDialog.getOpenFileNames(self, "Chọn tài liệu")[0]:
                self.add_document(file_name)
        self.m_changed = True
        self.set_notice(CHANGED_NOTICE)

    def _current_list(self):
        widget = self.tabWidget.currentWidget()
        for tab, lwg in ((self.imageTab, self.imageLwg), (self.videoTab, self.videoLwg), (self.docTab, self.docLwg)):
            if widget is tab:
                return lwg
        return None

    def remove(self, *_):
        lwg = self._current_list()
        if lwg is not None and lwg.currentItem() is not None:
            lwg.takeItem(lwg.row(lwg.currentItem()))
        self.m_changed = True
        self.set_notice(CHANGED_NOTICE)

    def apply(self, *_):
        if not self.m_ido:
            self.set_notice("Chưa chọn đối tượng để lưu")
            return
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        try:
            self._apply()
        finally:
            QApplication.restoreOverrideCursor()
        self.m_changed = False
        QApplication.beep()
        self.set_notice(green("Cập nhật thành công."))
        QTimer.singleShot(2500, self._clear_notice)

    def _clear_notice(self):
        if not sip.isdeleted(self):
            self.set_notice("")

    def _apply(self):
        db = context.database()
        ido = self.m_ido
        if self.m_changed:
            images, videos, documents = self.images(), self.videos(), self.documents()
            added_image, removed_image = Image.get_changed(self.m_images, images)
            added_video, removed_video = Video.get_changed(self.m_videos, videos)
            added_doc, removed_doc = Document.get_changed(self.m_documents, documents)

            # Xóa các chi tiết Media
            for img in removed_image:
                exec_query(db, "func_xoa_chitiet_hinhanh", ido, img.path_without_label())
            for v in removed_video:
                exec_query(db, "func_xoa_chitiet_video", ido, v.path_without_label())
            for doc in removed_doc:
                exec_query(db, "func_xoa_chitiet_tailieu", ido, doc.path_without_label())

            # Thêm vào bảng hình ảnh / video / tài liệu
            for img in added_image:
                exec_query(db, "func_them_hinhanh", img.path_without_label(), img.thumbnail())
                img.set_ido(self._scalar_int(db, "func_layid_hinhanh", img.path_without_label()))
            for v in added_video:
                exec_query(db, "func_them_video", v.path_without_label(), v.thumbnail())
                v.set_ido(self._scalar_int(db, "func_layid_video", v.path_without_label()))
            for doc in added_doc:
                exec_query(db, "func_them_tailieu", doc.path_without_label())
                doc.set_ido(self._scalar_int(db, "func_layid_tailieu", doc.path_without_label()))

            # Thêm vào bảng chi tiết hình ảnh / video / tài liệu
            for img in added_image:
                exec_query(db, "func_them_chitiet_hinhanh", ido, img.ido())
            for v in added_video:
                exec_query(db, "func_them_chitiet_video", ido, v.ido())
            for doc in added_doc:
                exec_query(db, "func_them_chitiet_tailieu", ido, doc.ido())
            # what the next changes are compared with
            self.m_images, self.m_videos, self.m_documents = images, videos, documents

        exec_query(db, "func_sua_ghichu", ido, self.notePte.toPlainText())

        if self.tabWidget.indexOf(self.m_attrib_tab) >= 0:
            pair = {
                "MBA": (Aircraft, self.mbaWidget),
                "XET": (Tank, self.xetWidget),
                "TTL": (Rocket, self.ttlWidget),
                "TAU": (Ship, self.tauWidget),
            }.get(self.m_code)
            if pair is not None:
                obj = pair[0]()
                pair[1].get_attrib(obj)
                obj.set_ido(ido)
                obj.auto_insert(db)

    @staticmethod
    def _scalar_int(db, sql: str, value: str) -> int:
        query = exec_query(db, sql, value)
        if query is not None and query.next():
            return int(query.value(0))
        return 0

    def cancel(self, *_):
        """Back to what is saved: the notes and the attributes too, whose changes m_changed does not tell."""
        if self.m_ido:
            self.view_media(self.m_ido)
        else:
            self.clear()

    def open_explorer(self, path: str | None = None):
        if path is None:
            lwg = self._current_list()
            if lwg is not None and lwg.currentItem() is not None:
                show_in_explorer(lwg.currentItem().toolTip())
            return
        show_in_explorer(path)

    def view(self, *_):
        widget = self.tabWidget.currentWidget()
        for tab, lwg, signal in (
            (self.imageTab, self.imageLwg, self.view_image),
            (self.videoTab, self.videoLwg, self.view_video),
            (self.docTab, self.docLwg, self.view_document),
        ):
            if widget is tab:
                item = lwg.currentItem()
                if item is not None:
                    signal.emit(item.toolTip())

    def load_from_folder(self, path: str | None = None) -> bool:
        """C++ slot loadFromFolder() (asks for the folder) and loadFromFolder(path)."""
        if path is None:
            path = QFileDialog.getExistingDirectory(self, "Chọn folder")
        if not path:
            return False

        ok = False
        d = QDir(path)
        d.setFilter(QDir.Filter.AllDirs | QDir.Filter.NoDotAndDotDot | QDir.Filter.NoSymLinks)
        for sub in d.entryList():
            lower = sub.lower()
            if lower == "1_anh":
                self.add_image_from_folder(f"{path}/1_Anh")
                ok = True
            elif lower == "2_video":
                self.add_video_from_folder(f"{path}/2_Video")
                ok = True
            elif lower == "3_huongdan":
                self.add_document_from_folder(f"{path}/3_HuongDan")
                ok = True
            else:
                QMessageBox.warning(self, "Tải từ folder", f"Không nhận dạng được folder:\n{path}/{sub}")

        self._update_tab_star(self.imageTab, self.imageLwg.count() > 0, "Hình ảnh")
        self._update_tab_star(self.videoTab, self.videoLwg.count() > 0, "Video")
        self._update_tab_star(self.docTab, self.docLwg.count() > 0, "Tài liệu")
        self._update_tab_star(self.noteTab, bool(self.notePte.toPlainText()), "Ghi chú")

        if ok:
            self.m_changed = True
            self.set_notice(CHANGED_NOTICE)
        return ok

    def _show(self, obj: BObjectAbstract):
        self.m_ido = obj.ido()
        self.m_name = obj.name()
        self.m_note = obj.note()
        self.m_images = obj.images()
        self.m_videos = obj.videos()
        self.m_documents = obj.documents()

        self.set_title(self.m_name)
        self.set_note(self.m_note)
        self.set_images(self.m_images)
        self.set_videos(self.m_videos)
        self.set_documents(self.m_documents)
        if self.m_browsing:
            self._show_first_image()

    def view_object(self, ido: str):
        o = BObjectAbstract()
        o.update_from_ido(context.database(), ido)
        self._show(o)

    def _view_attributed(self, cls, ido: str, page, widget):
        db = context.database()
        obj = cls()
        obj.update_from_ido(db, ido)
        obj.auto_update(db)
        self._show(obj)
        self.stackedWidget.setCurrentWidget(page)
        widget.view(obj)

    def view_aircraft(self, ido: str):
        self._view_attributed(Aircraft, ido, self.mbaPage, self.mbaWidget)

    def view_tank(self, ido: str):
        self._view_attributed(Tank, ido, self.xetPage, self.xetWidget)

    def view_rocket(self, ido: str):
        self._view_attributed(Rocket, ido, self.ttlPage, self.ttlWidget)

    def view_ship(self, ido: str):
        self._view_attributed(Ship, ido, self.tauPage, self.tauWidget)

    def show_context_menu(self, pos):
        menu = QMenu(self.imageLwg)
        menu.addAction("Làm mới", self.cancel)
        menu.addAction("Đổi chế độ xem", lambda *_: self.set_detail(not self.m_detail))
        menu.exec(self.imageLwg.mapToGlobal(pos))

    def create_connections(self):
        self.addBtn.clicked.connect(self.add)
        self.removeBtn.clicked.connect(self.remove)
        self.applyBtn.clicked.connect(self.apply)
        self.cancelBtn.clicked.connect(self.cancel)
        self.gotoBtn.clicked.connect(lambda *_: self.open_explorer())
        self.viewBtn.clicked.connect(self.view)
        self.loadFromFolderBtn.clicked.connect(lambda *_: self.load_from_folder())
        self.imageLwg.customContextMenuRequested.connect(self.show_context_menu)

    def add_image_from_folder(self, folder: str):
        self.imageLwg.clear()
        for f in _files_in(folder):
            self.add_image(f"{folder}/{f}")

    def add_video_from_folder(self, folder: str):
        self.videoLwg.clear()
        for f in _files_in(folder):
            self.add_video(f"{folder}/{f}")

    def add_document_from_folder(self, folder: str):
        self.docLwg.clear()
        for f in _files_in(folder):
            self.add_document(f"{folder}/{f}")

    def add_image(self, file_name: str):
        img = QImage()
        if img.load(file_name):
            thumb = img.scaled(32, 32, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
            item = QListWidgetItem(QIcon(QPixmap.fromImage(thumb)), file_name, self.imageLwg)
            item.setData(USER_ROLE, 0)
        else:
            QMessageBox.warning(None, "Thêm hình ảnh", f"Hình ảnh bị bỏ qua vì không thể đọc: {file_name}")

    def add_video(self, file_name: str):
        item = QListWidgetItem(QIcon(":/myicon/Video.svg"), file_name, self.videoLwg)
        item.setData(USER_ROLE, 0)

    def add_document(self, file_name: str):
        item = QListWidgetItem(QIcon(":/myicon/Document.svg"), file_name, self.docLwg)
        item.setData(USER_ROLE, 0)
