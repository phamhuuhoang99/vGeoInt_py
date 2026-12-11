"""Port of ProjectModel.cpp — new/open/save project, window title, recent projects."""

from pathlib import Path

from qgis.core import Qgis, QgsCoordinateReferenceSystem, QgsProject, QgsReadWriteContext, QgsTextAnnotation
from qgis.PyQt.QtCore import QStandardPaths
from qgis.PyQt.QtWidgets import QFileDialog, QMessageBox

from vgeoint.common.defines import SOFT_NAME
from vgeoint.common.utils import message_timeout, mouse_precision_decimal_places, settings

Btn = QMessageBox.StandardButton

# Text notes / counting tags (QgsTextAnnotation) are also stored under this element of the project file.
# QGIS 4 converts the legacy <Annotations> element (still written, for QGIS desktop) into items of the
# project's main annotation layer when it reads a project; vGeoInt neither draws that layer nor edits
# those items, so reopened notes vanished. vGeoInt recreates the notes from its own copy instead.
NOTES_ELEMENT = "vGeoIntNotes"


def write_notes(doc, project: QgsProject) -> int:
    """writeProject: a copy of every text note under <vGeoIntNotes>."""
    root = doc.documentElement()
    old = root.firstChildElement(NOTES_ELEMENT)
    if not old.isNull():
        root.removeChild(old)
    notes = doc.createElement(NOTES_ELEMENT)
    context = QgsReadWriteContext()
    context.setPathResolver(project.pathResolver())
    count = 0
    for annotation in project.annotationManager().annotations():
        if isinstance(annotation, QgsTextAnnotation):
            annotation.writeXml(notes, doc, context)
            count += 1
    root.appendChild(notes)
    return count


def _saved_main_layer_item_ids(doc) -> set[str]:
    """Ids of the items really saved in the main annotation layer (anything else came from the upgrade)."""
    ids = set()
    layer = doc.documentElement().firstChildElement("main-annotation-layer")
    if layer.isNull():
        return ids
    items = layer.elementsByTagName("item")
    for i in range(items.count()):
        item_id = items.at(i).toElement().attribute("id")
        if item_id:
            ids.add(item_id)
    return ids


def read_notes(doc, project: QgsProject) -> int:
    """readProject: recreate the notes saved by vGeoInt as QgsTextAnnotation (editable with the tools) and
    drop their converted copies from the main annotation layer."""
    notes = doc.documentElement().firstChildElement(NOTES_ELEMENT)
    if notes.isNull():
        return 0
    keep = _saved_main_layer_item_ids(doc)
    main = project.mainAnnotationLayer()
    for item_id in [i for i in main.items() if i not in keep]:
        main.removeItem(item_id)
    from vgeoint.app.maptools.annotation import realign_tag, tag_settings

    align = tag_settings()["Align"]
    context = QgsReadWriteContext()
    context.setPathResolver(project.pathResolver())
    count = 0
    child = notes.firstChildElement("TextAnnotationItem")
    while not child.isNull():
        annotation = QgsTextAnnotation()
        annotation.readXml(child, context)
        realign_tag(annotation, align)  # counting tags saved before their alignment was kept
        project.annotationManager().addAnnotation(annotation)
        count += 1
        child = child.nextSiblingElement("TextAnnotationItem")
    return count


def default_project_dir() -> str:
    """Documents\\vGeoInt. The C++ default, the application folder, is read-only in Program Files (and is
    the Python environment folder of an installed copy)."""
    path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)) / "vGeoInt"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(path)


class ProjectModel:
    def __init__(self, main_window):
        self.main_window = main_window
        self.project: QgsProject = main_window.project
        self.project_file_path = ""
        self.is_modified = False
        # "*" in the title as soon as the project changes (layers, styles, view...), not only on save/open
        self.project.isDirtyChanged.connect(self._dirty_changed)
        # text notes saved with the project and restored as notes (see NOTES_ELEMENT)
        self.project.writeProject.connect(self._write_notes)
        self.project.readProject.connect(self._read_notes)

    def _write_notes(self, doc):
        write_notes(doc, self.project)

    def _read_notes(self, doc):
        read_notes(doc, self.project)

    def _dirty_changed(self, _dirty: bool):
        try:
            self.update_window_title()
        except RuntimeError:  # window already deleted (the project singleton outlives it)
            pass

    def _start_dir(self, key: str) -> str:
        """Folder for the open / save dialogs: the current project's, else the last one used, else Documents."""
        if self.project_file_path:
            return str(Path(self.project_file_path).parent)
        s = settings()
        for k in (key, "Project/SaveDir", "Project/OpenDir"):
            value = s.value(k, "")
            if value and Path(value).is_dir():
                return value
        return default_project_dir()

    def update_crs(self, *_):
        crs = self.project.crs()
        self.main_window.map_canvas.setDestinationCrs(crs)

        is_geographic = crs.isGeographic()
        kind = "GEO" if is_geographic else "PROJ"
        self.main_window.coordinate_widget.set_text(f"{kind} ({crs.description()})")
        self.main_window.coordinate_widget.set_precision(mouse_precision_decimal_places(is_geographic))

    def _confirm_discard(self, title: str) -> bool:
        """Ask to save unsaved changes. Return False when the user cancels."""
        if not self.has_unsaved_changes():
            return True
        result = QMessageBox.question(
            self.main_window,
            title,
            "Dự án hiện tại có thay đổi chưa lưu. Bạn có muốn lưu không?",
            Btn.Save | Btn.Discard | Btn.Cancel,
        )
        if result == Btn.Save:
            return self.save_project()
        return result != Btn.Cancel

    def new_project(self):
        if not self._confirm_discard("Dự án mới"):
            return

        self.project.clear()
        # clear() could leave a note behind (seen with counting tags): remove whatever is left
        manager = self.project.annotationManager()
        for annotation in list(manager.annotations()):
            manager.removeAnnotation(annotation)
        self.project_file_path = ""
        self.is_modified = False

        # Set default CRS
        epsg_id = int(settings().value("MapCanvas/EPSG", 4326))
        srs = QgsCoordinateReferenceSystem.fromEpsgId(epsg_id)
        self.project.setCrs(srs)
        self.project.setEllipsoid(srs.ellipsoidAcronym())

        self.update_window_title()
        self.main_window.message_bar.pushMessage(
            "Dự án mới", "Đã tạo dự án mới", Qgis.MessageLevel.Info, message_timeout()
        )

    def open_project(self, file_name: str | None = None) -> bool:
        """Open `file_name`, or ask for a project file when it is None (recent projects pass the path)."""
        s = settings()
        directory = self._start_dir("Project/OpenDir")

        if not file_name:
            file_name, _ = QFileDialog.getOpenFileName(
                self.main_window, "Mở dự án", directory, "QGIS Project Files (*.qgz *.qgs);;All Files (*)"
            )
        if not file_name:
            return False

        if not self._confirm_discard("Mở dự án"):
            return False

        if not self.project.read(file_name):
            QMessageBox.critical(self.main_window, "Lỗi", f"Không thể mở dự án:\n{file_name}")
            return False
        self.show_project_layers()

        self.project_file_path = file_name
        self.is_modified = False
        self.update_window_title()
        self.add_to_recent_projects(file_name)

        store_dir = str(Path(file_name).parent)
        if store_dir != directory:
            s.setValue("Project/OpenDir", store_dir)

        self.main_window.message_bar.pushMessage(
            "Mở dự án", f"Đã mở dự án: {Path(file_name).name}", Qgis.MessageLevel.Info, message_timeout()
        )
        return True

    def show_project_layers(self):
        """Put the layers of the project just read on the map. The layer tree / canvas bridge did not pick
        them up after QgsProject.read(): the layers were in "Layers" but the map stayed empty. Its first
        update zooms to the full extent, so the view saved in the project is put back afterwards."""
        canvas = self.main_window.map_canvas
        saved_view = canvas.extent()
        self.main_window.layer_tree_map_canvas_bridge.setCanvasLayers()
        if not saved_view.isEmpty():
            canvas.setExtent(saved_view)
        canvas.refresh()

    def save_project(self) -> bool:
        if not self.project_file_path:
            return self.save_project_as()
        return self.save_project_to_file(self.project_file_path)

    def save_project_as(self) -> bool:
        s = settings()
        directory = self._start_dir("Project/SaveDir")

        file_name, _ = QFileDialog.getSaveFileName(
            self.main_window,
            "Lưu dự án với tên...",
            directory,
            "QGIS Project Files (*.qgz);;QGIS Project Files (*.qgs);;All Files (*)",
        )
        if not file_name:
            return False

        # Add extension if not provided
        if not file_name.endswith((".qgz", ".qgs")):
            file_name += ".qgz"  # Default to compressed format

        if not self.save_project_to_file(file_name):
            return False

        self.project_file_path = file_name
        self.is_modified = False
        self.update_window_title()
        self.add_to_recent_projects(file_name)

        store_dir = str(Path(file_name).parent)
        if store_dir != directory:
            s.setValue("Project/SaveDir", store_dir)
        return True

    def save_project_to_file(self, file_name: str) -> bool:
        if self.project.write(file_name):
            self.main_window.message_bar.pushMessage(
                "Lưu dự án", f"Đã lưu dự án: {Path(file_name).name}", Qgis.MessageLevel.Info, message_timeout()
            )
            return True
        QMessageBox.critical(self.main_window, "Lỗi", f"Không thể lưu dự án:\n{file_name}")
        return False

    def has_unsaved_changes(self) -> bool:
        return self.is_modified or self.project.isDirty()

    def set_project_modified(self, modified: bool = True):
        self.is_modified = modified
        self.update_window_title()

    def get_recent_projects(self) -> list[str]:
        return settings().value("Project/RecentProjects", []) or []

    def add_to_recent_projects(self, file_path: str):
        recent = [p for p in self.get_recent_projects() if p != file_path]
        recent.insert(0, file_path)
        settings().setValue("Project/RecentProjects", recent[:10])  # Keep only last 10 projects

    def clear_recent_projects(self):
        settings().remove("Project/RecentProjects")

    def update_window_title(self):
        title = SOFT_NAME
        if self.project_file_path:
            title += " - " + Path(self.project_file_path).name
        if self.has_unsaved_changes():
            title += " *"
        self.main_window.setWindowTitle(title)
