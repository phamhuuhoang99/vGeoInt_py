"""Bảng thuộc tính of a vector layer (not in the C++ app; like ArcMap's "Open Attribute Table").

QGIS' QgsDualView in table mode: sortable columns, rows and map selection kept in sync, plus the usual
ArcMap table tools (show selected only, select all / invert / clear, zoom / pan to the selection).
"""

from qgis.core import QgsVectorLayer
from qgis.gui import QgsAttributeEditorContext, QgsAttributeTableFilterModel, QgsDualView, QgsMapCanvas
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtWidgets import QDialog, QLabel, QToolBar, QVBoxLayout

from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.utils import get_icon

FilterMode = QgsAttributeTableFilterModel.FilterMode


class AttributeTableDialog(QDialog):
    def __init__(self, layer: QgsVectorLayer, map_canvas: QgsMapCanvas | None, parent=None):
        super().__init__(parent)
        self.layer = layer
        self.map_canvas = map_canvas
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowIcon(get_icon("mActionOpenTable.svg"))
        self.resize(900, 500)

        context = QgsAttributeEditorContext()
        if map_canvas is not None:
            context.setMapCanvas(map_canvas)
        self.view = QgsDualView(self)
        self.view.init(layer, map_canvas, context=context)
        self.view.setView(QgsDualView.ViewMode.AttributeTable)

        bar = QToolBar(self)
        bar.setIconSize(QSize(20, 20))
        self.show_selected_act = bar.addAction(get_icon("mActionFilter2.svg"),
                                               "Chỉ hiện đối tượng đang chọn")
        self.show_selected_act.setCheckable(True)
        self.show_selected_act.toggled.connect(self.set_show_selected)
        bar.addSeparator()
        bar.addAction(get_icon("mActionSelectAll.svg"), "Chọn tất cả", self.layer.selectAll)
        bar.addAction(get_icon("mActionInvertSelection.svg"), "Đảo chọn", self.layer.invertSelection)
        bar.addAction(get_icon("mActionDeselectAll.svg"), "Bỏ chọn", self.layer.removeSelection)
        bar.addSeparator()
        self.zoom_act = bar.addAction(get_icon("mActionZoomToSelected.svg"), "Phóng tới đối tượng chọn",
                                      self.zoom_to_selected)
        self.pan_act = bar.addAction(get_icon("mActionPanToSelected.svg"), "Di chuyển tới đối tượng chọn",
                                     self.pan_to_selected)

        self.count_label = QLabel(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(bar)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.count_label)

        layer.selectionChanged.connect(self.update_count)
        layer.featureAdded.connect(self.update_count)
        layer.featuresDeleted.connect(self.update_count)
        layer.nameChanged.connect(self.update_count)
        layer.willBeDeleted.connect(self.close)  # layer removed from the project
        self.update_count()

    def set_show_selected(self, on: bool):
        self.view.setFilterMode(FilterMode.ShowSelected if on else FilterMode.ShowAll)

    def update_count(self, *_):
        selected, total = self.layer.selectedFeatureCount(), self.layer.featureCount()
        self.setWindowTitle(f"Bảng thuộc tính - {self.layer.name()} :: {total} đối tượng, {selected} được chọn")
        self.count_label.setText(f"{selected} / {total} đối tượng được chọn")
        for act in (self.zoom_act, self.pan_act):
            act.setEnabled(selected > 0 and self.map_canvas is not None)

    def zoom_to_selected(self, *_):
        if self.map_canvas is not None:
            self.map_canvas.zoomToSelected(self.layer)

    def pan_to_selected(self, *_):
        if self.map_canvas is not None:
            self.map_canvas.panToSelected(self.layer)


def open_attribute_table(layer: QgsVectorLayer, map_canvas, parent) -> AttributeTableDialog:
    """One table per layer: bring an open one to the front instead of opening a second."""
    for dlg in parent.findChildren(AttributeTableDialog):
        if dlg.layer is layer and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return dlg
    dlg = add_minimize_button(AttributeTableDialog(layer, map_canvas, parent))
    dlg.show()
    return dlg
