"""Port of qgsmaptooladdfeature.cpp + EditAttributeDialog.cpp.

The C++ app carried a copy of QGIS' QgsMapToolDigitizeFeature; PyQGIS exposes the same class, so only
the add-feature behaviour (attribute dialog + topological points) is ported here.
"""

from qgis.core import Qgis, QgsFeature, QgsProject, QgsVectorLayer
from qgis.gui import (
    QgsAdvancedDigitizingDockWidget,
    QgsMapCanvas,
    QgsMapMouseEvent,
    QgsMapToolCapture,
    QgsMapToolDigitizeFeature,
)
from qgis.PyQt.QtCore import QEvent, QMetaType, QPointF, Qt
from qgis.PyQt.QtGui import QMouseEvent
from qgis.PyQt.QtWidgets import QDialog, QGridLayout, QLabel, QLineEdit, QPushButton

from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.utils import message_timeout

Mode = QgsMapToolCapture.CaptureMode


INTEGER_TYPES = (QMetaType.Type.Int, QMetaType.Type.LongLong, QMetaType.Type.UInt, QMetaType.Type.ULongLong)


def parse_value(field, text: str):
    """The value of `text` for `field`; ValueError if it does not fit.

    Numbers are parsed here: QgsField.convertCompatible("1.5") gives 15 for an integer field (the dot is
    read as a thousands separator). A comma is accepted as the decimal separator."""
    if field.type() in INTEGER_TYPES:
        number = float(text.replace(",", "."))
        if not number.is_integer():
            raise ValueError("not an integer")
        return int(number)
    if field.type() == QMetaType.Type.Double:
        return float(text.replace(",", "."))
    value = field.convertCompatible(text)
    if value is None:
        raise ValueError("not convertible")
    return value


class EditAttributeDialog(QDialog):
    def __init__(self, parent, feature: QgsFeature, title: str = "Nhập thuộc tính"):
        super().__init__(parent)
        self.feature = feature
        self.setWindowTitle(title)
        self.setModal(True)

        grid = QGridLayout(self)
        fields = feature.fields()
        self.line_edits = []
        for i, field in enumerate(fields):
            grid.addWidget(QLabel(field.name(), self), i, 0, 1, 1)
            edit = QLineEdit(self)
            # Pre-fill current values (used when editing an existing feature's attributes).
            value = feature.attribute(i)
            if value is not None and not (hasattr(value, "isNull") and value.isNull()):
                edit.setText(str(value))
            grid.addWidget(edit, i, 1, 1, 4)
            self.line_edits.append(edit)

        # Wrong values are reported here and the dialog stays open (not in the C++ app).
        self.error_lbl = QLabel(self)
        self.error_lbl.setStyleSheet("color: red")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.hide()
        grid.addWidget(self.error_lbl, fields.count() + 1, 0, 1, 5)

        ok_btn = QPushButton("Đồng ý", self)
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Thoát", self)
        cancel_btn.setDefault(False)
        grid.addWidget(ok_btn, fields.count(), 3, 1, 1)
        grid.addWidget(cancel_btn, fields.count(), 4, 1, 1)

        ok_btn.clicked.connect(self._accept)
        cancel_btn.clicked.connect(self.reject)
        self.adjustSize()

    def values(self) -> list:
        """Typed values of the edits: "" -> NULL, "12" -> 12 for an integer field...

        Raises ValueError naming the field when a text does not fit its type. (The C++ stored every value as
        text: an empty or non-numeric number field made "Lưu thay đổi" fail after the Shapefile driver had
        already written the feature, so each new try added it again.)"""
        result = []
        for field, edit in zip(self.feature.fields(), self.line_edits):
            text = edit.text().strip() if field.type() != QMetaType.Type.QString else edit.text()
            if text == "":
                result.append(None)
                continue
            if field.type() == QMetaType.Type.QString and field.length() > 0 and len(text) > field.length():
                raise ValueError(f"Trường \"{field.name()}\": tối đa {field.length()} ký tự")
            try:
                value = parse_value(field, text)
            except (ValueError, TypeError, OverflowError):
                raise ValueError(f"Trường \"{field.name()}\" ({field.friendlyTypeString()}): giá trị \"{text}\" "
                                 "không hợp lệ") from None
            result.append(value)
        return result

    def _accept(self, *_):
        try:
            values = self.values()
        except ValueError as e:
            self.error_lbl.setText(str(e))
            self.error_lbl.show()
            self.adjustSize()
            return
        for i, value in enumerate(values):
            self.feature.setAttribute(i, value)
        self.accept()  # exec() returns Accepted (the C++ only closed the dialog)


class AddFeatureTool(QgsMapToolDigitizeFeature):
    def __init__(self, canvas: QgsMapCanvas, cad_dock: QgsAdvancedDigitizingDockWidget, mode: Mode, message_bar=None):
        super().__init__(canvas, cad_dock, mode)
        self.digitizingCompleted.connect(self.digitized)
        if message_bar is not None:
            self.messageEmitted.connect(
                lambda msg, level=Qgis.MessageLevel.Info: message_bar.pushMessage(msg, level, message_timeout())
            )
        self._swallow_release = False

    # ------------------------------------------------- double-click to finish
    # Not in the C++ app (right-click only): a double-click also finishes a line/polygon. Qt delivers
    # press, release (adds the last vertex), double-click (finish), release (must not start a new one).
    def canvasDoubleClickEvent(self, e):
        if self.mode() not in (Mode.CaptureLine, Mode.CapturePolygon) or e.button() != Qt.MouseButton.LeftButton:
            super().canvasDoubleClickEvent(e)
            return
        finish = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(e.pos()),
            e.globalPosition(),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            e.modifiers(),
        )
        self._swallow_release = True
        self.cadCanvasReleaseEvent(QgsMapMouseEvent(self.canvas(), finish))

    def cadCanvasReleaseEvent(self, e):
        if self._swallow_release and e.button() == Qt.MouseButton.LeftButton:
            self._swallow_release = False
            return
        super().cadCanvasReleaseEvent(e)

    def current_layer(self) -> QgsVectorLayer | None:
        layer = self.canvas().currentLayer()
        return layer if isinstance(layer, QgsVectorLayer) else None

    def add_feature(self, layer: QgsVectorLayer, feature: QgsFeature) -> bool:
        if layer is None or not layer.isEditable():
            return False
        if feature.fields().count():
            # "Thoát": the drawn feature is dropped (the C++ still added it, with empty attributes).
            if not add_minimize_button(EditAttributeDialog(self.canvas(), feature)).exec():
                self.messageEmitted.emit("Đã hủy đối tượng vừa vẽ", Qgis.MessageLevel.Info)
                return False
        result = layer.addFeature(feature)
        layer.triggerRepaint()
        return result

    def digitized(self, feature: QgsFeature):
        layer = self.current_layer()
        f = QgsFeature(feature)
        if layer is not None and not f.fields().count():
            f.setFields(layer.fields(), True)
        if not self.add_feature(layer, f) or self.mode() not in (Mode.CaptureLine, Mode.CapturePolygon):
            return

        project = QgsProject.instance()
        intersection_layers = project.avoidIntersectionsLayers()
        if intersection_layers:  # try to add topological points also to background layers
            for vl in intersection_layers:
                if vl.geometryType() == Qgis.GeometryType.Polygon and vl.isEditable():
                    vl.addTopologicalPoints(f.geometry())
        elif project.topologicalEditing():
            layer.addTopologicalPoints(f.geometry())
