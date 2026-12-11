"""Port of LayerPanelModel.cpp."""

from qgis.core import Qgis, QgsLayerTreeGroup
from qgis.PyQt.QtWidgets import QMessageBox

from vgeoint.common.utils import message_timeout

Btn = QMessageBox.StandardButton


class LayerPanelModel:
    def __init__(self, main_window):
        self.main_window = main_window

    def remove_layer(self, *_):
        title = "Gỡ bỏ layer hoặc group"
        selected_nodes = self.main_window.layer_tree_view.selectedNodes(True)
        if not selected_nodes:
            self.main_window.message_bar.pushMessage(
                title, "Không có layer hoặc group được chọn", Qgis.MessageLevel.Warning, message_timeout()
            )
            return

        msg = f"Bạn có chắc chắn muốn gỡ bỏ {len(selected_nodes)} mục?"
        result = QMessageBox.warning(self.main_window, title, msg, Btn.Ok | Btn.Cancel)
        if result == Btn.Ok:
            for node in selected_nodes:
                parent_group = node.parent()
                if isinstance(parent_group, QgsLayerTreeGroup):
                    parent_group.removeChildNode(node)
            self.main_window.map_canvas.refresh()
