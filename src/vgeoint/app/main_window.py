"""Port of MainWindow.cpp — same docks, toolbars, menus, order, icons and texts as the C++ app."""

from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFileUtils,
    QgsLayerTreeModel,
    QgsMapLayer,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.gui import (
    QgsAdvancedDigitizingDockWidget,
    QgsDockWidget,
    QgsExtentWidget,
    QgsLayerTreeMapCanvasBridge,
    QgsLayerTreeView,
    QgsMapCanvas,
    QgsMapCanvasAnnotationItem,
    QgsMapOverviewCanvas,
    QgsMapTool,
    QgsMapToolPan,
    QgsMapToolZoom,
    QgsMessageBar,
    QgsRubberBand,
    QgsStatusBar,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QSize, Qt, QTimer
from qgis.PyQt.QtGui import QAction, QColor, QCursor, QIcon, QKeySequence
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDockWidget,
    QGridLayout,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from vgeoint.app import maptools
from vgeoint.app.compare_view import CompareView
from vgeoint.app.create_features_panel import CreateFeaturesPanel
from vgeoint.app.gpkg_keeper import GpkgKeeper
from vgeoint.app.layer_panel_menu import LayerPanelMenu
from vgeoint.app.main_controller import MainController
from vgeoint.app.maptools.add_feature import EditAttributeDialog
from vgeoint.app.maptools.cursor_tool import CursorTool
from vgeoint.app.maptools.edit_tools import MoveFeatureTool, SelectFeatureTool, VertexEditTool
from vgeoint.app.maptools.measure import MeasureTool
from vgeoint.app.menu_bar import MenuBar
from vgeoint.app.overview import OverviewSync, ViewMarker
from vgeoint.app.plugins import load_plugins
from vgeoint.app.status_widgets import CoordinateWidget, ScaleWidget
from vgeoint.app.watches import WatchScheduler
from vgeoint.common import theme
from vgeoint.common.defines import CATALOG_NAME, ENGINE_NAME, SOFT_NAME, VERSION
from vgeoint.common.minimize import add_minimize_button
from vgeoint.common.open_files import launch
from vgeoint.common.paths import RESOURCES_DIR
from vgeoint.common.ui import load_ui_class
from vgeoint.common.utils import get_icon, message_timeout, settings

Ui_MainWindowClass = load_ui_class("app", "MainWindow")

Btn = QMessageBox.StandardButton
Fixed = QSizePolicy.Policy.Fixed
LEFT = Qt.DockWidgetArea.LeftDockWidgetArea
LEFT_RIGHT = Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea
# Version of the saved window layout (QMainWindow.saveState). Layouts saved by older versions (other docks and
# toolbars) are ignored: restoring one could crash Qt when the window was shown. Bump when docks/toolbars change.
WINDOW_STATE_VERSION = 2
OVERVIEW_MIN_HEIGHT = 120
OVERVIEW_DEFAULT_HEIGHT = 220
DOCK_DEFAULT_WIDTH = 260

T_METADATA_VIEWER = "T_MetadataViewer"
T_ANNOTATION_MANAGER = "T_AnnotationManager"
V_SHAPE_FILE_CREATING = "V_ShapeFileCreating"
V_VECTOR_RENDER = "V_VectorRenderPlugin"
V_VECTOR_LABELING = "V_VectorLabelingPlugin"

SLIDER_STYLE = (
    "QSlider::groove:horizontal { border: 1px solid #bbb; background: white; height: 12px; border-radius: 4px; }"
    "QSlider::sub-page:horizontal{ background: %1; border: 1px solid #777; height: 12px; border-radius: 4px; }"
    "QSlider::add-page:horizontal{ background: #fff; border: 1px solid #777; height: 12px; border-radius: 4px; }"
    "QSlider::handle:horizontal{ background: qlineargradient(x1 : 0, y1 : 0, x2 : 1, y2 : 1, stop : 0 #eee, stop:1 #ccc); border: 1px solid #777; width: 13px; margin-top: -2px; margin-bottom: -2px; border-radius: 4px; }"
    "QSlider::handle:horizontal:hover{ background: qlineargradient(x1 : 0, y1 : 0, x2 : 1, y2 : 1, stop : 0 #fff, stop:1 #ddd); border: 1px solid #444; border-radius: 4px; }"
    "QSlider::sub-page:horizontal:disabled{ background: #bbb; border-color: #999; }"
    "QSlider::add-page : horizontal : disabled{ background: #eee; border-color: #999; }"
    "QSlider::handle : horizontal : disabled{ background: #eee; border: 1px solid #aaa; border-radius: 4px; }"
)
LINE_EDIT_STYLE = "QLineEdit { border: 1px solid #777; border-radius: 4px; margin-left: 4px; margin-right: 4px;}"
# The value boxes are only 18 px high: the theme's input padding would hide the text.
MODERN_VALUE_EDIT_STYLE = "QLineEdit { margin: 0 4px; padding: 0 2px; border-radius: 4px; }"
# Tighter than the Windows 11 style's wide menu bar items.
MENU_BAR_STYLE = (
    "QMenuBar::item { padding: 4px 8px; margin: 0px; border-radius: 4px; }"
    "QMenuBar::item:selected { background-color: #e5f3ff; }"
    "QMenuBar::item:pressed { background-color: #cce8ff; }"
)
TOOL_BUTTON_STYLE = (
    "QToolBar { spacing: 0px; }"
    "QToolBar QToolButton { border: 1px solid transparent; border-radius: 3px; padding: 1px; }"
    "QToolBar QToolButton:hover { background-color: #e5f3ff; border-color: #cce8ff; }"
    "QToolBar QToolButton:checked { background-color: #cce8ff; border-color: #3d8ee0; }"
    "QToolBar QToolButton:pressed { background-color: #99d1ff; }"
)
LAYER_TREE_STYLE = (
    "QgsLayerTreeView::item:selected { background-color: #cce8ff; color: black; }"
    "QgsLayerTreeView::item:selected:active { background-color: #99d1ff; }"
)


CLASSIC_STATE_KEY = "WindowState"
MODERN_STATE_KEY = "WindowStateModern"


def _window_state_key() -> str:
    """Each theme keeps its own window layout: Modern hides the classic toolbars, Classic must not inherit that."""
    return MODERN_STATE_KEY if theme.is_modern() else CLASSIC_STATE_KEY


def _slider_style(color: str) -> str:
    return SLIDER_STYLE.replace("%1", color)


def _value_edit(text: str, tooltip: str, size: QSize, parent) -> QLineEdit:
    edit = QLineEdit(text, parent)
    edit.setToolTip(tooltip)
    theme.bind(edit, LINE_EDIT_STYLE, MODERN_VALUE_EDIT_STYLE)
    edit.setSizePolicy(Fixed, Fixed)
    edit.setFixedSize(size)
    edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return edit


class MainWindow(QMainWindow, Ui_MainWindowClass):
    _instance = None

    def __init__(self, parent=None):
        super().__init__(parent)
        if MainWindow._instance is not None:
            QMessageBox.critical(self, SOFT_NAME, "Phần mềm đang hoạt động!")
            return

        self.setupUi(self)
        self.setWindowTitle(SOFT_NAME)
        self.setWindowIcon(QIcon(str(RESOURCES_DIR / "vGeoInt.ico")))
        self.setAcceptDrops(True)
        MainWindow._instance = self
        self.project = QgsProject.instance()
        self.gpkg_keeper = GpkgKeeper(self.project, self)

        self._files_waiting: list[str] = []
        self.plugins: dict[str, list] = {}  # name -> [action, plugin]
        self.rubber_band: QgsRubberBand | None = None

        self.main_controller = MainController(self)
        self.watch_scheduler = WatchScheduler(self)
        self.watch_scheduler.found.connect(self.main_controller.watch_found)
        self.watch_scheduler.first_result.connect(self.main_controller.watch_started)

        self.create_menu_bar()
        self.create_map_canvas()
        self.compare_view = CompareView(self)
        self.create_layer_panel()
        self.create_overview()
        self.create_status_bar()

        self.load_supported_raster_formats()
        self.load_supported_vector_formats()
        self.load_plugins()
        self.create_plugin_actions()

        self.create_cad_widget()
        self.create_canvas_tools()

        self.create_view_tool_bar()
        self.create_data_tool_bar()
        self.create_vector_tool_bar()
        self.create_raster_tool_bar()
        self.create_module_tool_bar()
        self.create_connections()
        self.load_settings()

        # The active map tool shows as a pressed (blue) toolbar button: QgsMapTool checks its action
        # on activation, which needs checkable actions.
        for tool in vars(self).values():
            if isinstance(tool, QgsMapTool) and tool.action() is not None:
                tool.action().setCheckable(True)
        theme.bind(self, TOOL_BUTTON_STYLE + MENU_BAR_STYLE)  # Hiện đại: stylesheet chung của chủ đề

        # Thiết lập map tool mặc định
        self.map_canvas.setMapTool(self.tool_pan_map)  # the C++ app starts with Chọn đối tượng

        # Hệ tọa độ mặc định ban đầu
        epsg_id = int(settings().value("MapCanvas/EPSG", 4326))
        srs = QgsCoordinateReferenceSystem.fromEpsgId(epsg_id)
        self.project.setCrs(srs)
        self.project.setEllipsoid(srs.ellipsoidAcronym())

        # Modern theme layout (ribbon, Ctrl+K, start screen, toasts); hidden and inactive in the Classic theme.
        from vgeoint.app.modern.layout import ModernLayout

        self.modern_layout = ModernLayout(self)

    def createPopupMenu(self):
        # Modern theme: no toolbar list on right click (the classic toolbars are replaced by the ribbon).
        if theme.is_modern():
            return None
        return super().createPopupMenu()

    # ------------------------------------------------------------- accessors
    @classmethod
    def instance(cls) -> "MainWindow | None":
        return cls._instance

    def active_layer(self) -> QgsMapLayer | None:
        return self.layer_tree_view.currentLayer() if self.layer_tree_view else None

    def cad_dock_widget(self) -> QgsAdvancedDigitizingDockWidget:
        return self.advanced_digitizing_dock_widget

    def raster_layers(self) -> list[QgsRasterLayer]:
        return [l for l in self.map_canvas.layers() if l.type() == Qgis.LayerType.Raster]

    def vector_layers(self) -> list[QgsVectorLayer]:
        return [l for l in self.map_canvas.layers() if l.type() == Qgis.LayerType.Vector]

    def selected_layers(self) -> list[QgsMapLayer]:
        return self.layer_tree_view.selectedLayers()

    def freeze_canvases(self, frozen: bool = True):
        self.map_canvas.freeze(frozen)

    def get_plugin_action_by_code(self, code: str) -> QAction | None:
        entry = self.plugins.get(code)
        return entry[0] if entry else None

    # ---------------------------------------------------------------- events
    def closeEvent(self, event):
        # Check for unsaved project changes
        if self.main_controller.has_unsaved_changes():
            result = QMessageBox.question(
                self,
                "Thoát chương trình",
                "Dự án có thay đổi chưa lưu. Bạn có muốn lưu trước khi thoát không?",
                Btn.Save | Btn.Discard | Btn.Cancel,
            )
            if result == Btn.Save and not self.main_controller.save_project():
                event.ignore()  # User cancelled save
                return
            if result == Btn.Cancel:
                event.ignore()  # User cancelled close
                return
        elif QMessageBox.question(self, "Thoát chương trình", "Bạn có chắc chắn muốn thoát?") != Btn.Yes:
            event.ignore()
            return

        self.save_settings()
        self.watch_scheduler.shutdown()
        self.compare_view.stop()
        super().closeEvent(event)
        self.disconnect_project_signals()
        self.gpkg_keeper.close()
        self.delete_extent_dialogs()
        self.delete_map_tools()

    def disconnect_project_signals(self):
        """QgsProject is a singleton that outlives this window; drop our connections to it."""
        for signal, slot in (
            (self.project.crsChanged, self.main_controller.update_crs),
            (self.project.annotationManager().annotationAdded, self.annotation_created),
            (self.project.annotationManager().annotationAboutToBeRemoved, self.annotation_about_to_be_removed),
            (self.project.layersAdded, self._watch_layers),
            (self.project.layersRemoved, self._layers_removed),
            (self.project.isDirtyChanged, self.main_controller.project_model._dirty_changed),
            (self.project.writeProject, self.main_controller.project_model._write_notes),
            (self.project.readProject, self.main_controller.project_model._read_notes),
        ):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass  # already disconnected

    def delete_extent_dialogs(self):
        """Delete dialogs with a QgsExtentWidget (e.g. Google Earth Engine) before the canvas.

        Its "draw on canvas" tool owns a rubber band that lives in the canvas scene: destroyed after the
        canvas, the band would be deleted twice (crash on exit).
        """
        for widget in self.findChildren(QgsExtentWidget):
            if not sip.isdeleted(widget) and widget.window() is not self:
                sip.delete(widget.window())

    def delete_map_tools(self):
        """Delete map tools while the canvas and CAD dock still exist (the C++ destructor did the same).

        The tools are owned by Python; if they outlive the canvas, their C++ destructors touch freed
        objects at interpreter shutdown.
        """
        self.map_canvas.unsetMapTool(self.map_canvas.mapTool())
        for name in [n for n in vars(self) if n.startswith("tool_")]:
            tool = getattr(self, name)
            if tool is not None and not sip.isdeleted(tool):
                if isinstance(tool, MeasureTool):
                    tool.dialog.close()
                helper = getattr(tool, "annotations", None)  # CursorTool's annotation picker
                if helper is not None and not sip.isdeleted(helper):
                    sip.delete(helper)
                sip.delete(tool)
            setattr(self, name, None)

    def _supported(self, file_name: str) -> str | None:
        ext = Path(file_name).suffix.lstrip(".").upper()
        if ext in self.supported_raster_formats:
            return "raster"
        if ext in self.supported_vector_formats:
            return "vector"
        return None

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() and any(self._supported(u.toLocalFile()) for u in mime.urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.open_files([f for f in (u.toLocalFile() for u in event.mimeData().urls()) if self._supported(f)])

    def open_files(self, file_names: list[str]):
        for file_name in file_names:
            kind = self._supported(file_name)
            if kind == "raster" and Path(file_name).suffix.lstrip(".").upper() in self.supported_vector_formats:
                kind = "raster" if QgsRasterLayer(file_name).isValid() else "vector"  # .gpkg, .kml... may be either
            if kind == "vector":
                self.main_controller.add_vector(file_name)
            else:  # tells when it cannot be read
                self.main_controller.add_raster(file_name)

    def open_from_outside(self, file_names: list[str], *_):
        """Files that vGeoCatalog sent: this window comes forward and the map goes to them. A file that is open already is
        not added again."""
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self._files_waiting += file_names
        self._open_waiting_files()

    def _open_waiting_files(self, *_):
        if QApplication.activeModalWidget() is not None:  # a dialog is using the layers as they are
            QTimer.singleShot(500, self._open_waiting_files)
            return
        files, self._files_waiting = self._files_waiting, []
        for file_name in files:
            def opened(path=Path(file_name)):
                return next((lyr for lyr in self.project.mapLayers().values()
                             if Path(lyr.source().partition("|")[0]) == path), None)

            if opened() is None:
                self.open_files([file_name])
            layer = opened()
            if layer is not None:
                self.layer_tree_view.setCurrentLayer(layer)
                self.layer_panel_menu.zoom_to_layer(layer)

    # --------------------------------------------------------------- plugins
    def load_plugins(self):
        for name, plugin in load_plugins(self).items():
            plugin.setWindowFlags(plugin.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
            add_minimize_button(plugin)
            self.plugins[name] = [None, plugin]

    def load_supported_raster_formats(self):
        filters = QgsProviderRegistry.instance().fileRasterFilters()
        self.supported_raster_formats = sorted({e.upper() for e in QgsFileUtils.extensionsFromFilter(filters)})

    def load_supported_vector_formats(self):
        filters = QgsProviderRegistry.instance().fileVectorFilters()
        self.supported_vector_formats = sorted({e.upper() for e in QgsFileUtils.extensionsFromFilter(filters)})

    def create_plugin_actions(self):
        # Thêm menu từ plugins
        mb = self.menu_bar_
        insert_raster_separator = len(mb.raster_menu.actions()) > 0
        for key, entry in self.plugins.items():
            plugin = entry[1]
            if key.startswith("V_"):
                menu = mb.vector_menu
            elif key.startswith("R_"):
                menu = mb.raster_menu
                if insert_raster_separator:
                    menu.addSeparator()
                    insert_raster_separator = False
            elif key.startswith("T_"):
                menu = mb.tool_menu
            else:
                continue
            entry[0] = QAction(plugin.get_icon(), plugin.vn_name(), menu)
            menu.addAction(entry[0])

    # --------------------------------------------------------------- widgets
    def create_menu_bar(self):
        # Named menu_bar_ to avoid shadowing QMainWindow.menuBar().
        self.menu_bar_ = MenuBar(self.mainMenuBar)

    def create_map_canvas(self):
        s = settings()
        color = QColor(
            int(s.value("MapCanvas/Red", 255)),
            int(s.value("MapCanvas/Green", 255)),
            int(s.value("MapCanvas/Blue", 255)),
        )

        central = self.centralWidget
        self.map_canvas = QgsMapCanvas(central)
        self.map_canvas.freeze(False)
        self.map_canvas.setVisible(True)
        self.map_canvas.setCanvasColor(color)
        self.map_canvas.enableAntiAliasing(True)
        layout = QGridLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)

        self.message_bar = QgsMessageBar(central)
        self.message_bar.setSizePolicy(QSizePolicy.Policy.Minimum, Fixed)

        layout.addWidget(self.map_canvas, 0, 0, 2, 1)
        layout.addWidget(self.message_bar, 0, 0, 1, 1)

    def create_layer_panel(self):
        self.layer_panel_widget = QgsDockWidget("Layers", self)
        self.layer_panel_widget.setObjectName("LayerPanelWidget")
        self.layer_panel_widget.setAllowedAreas(LEFT_RIGHT)

        layer_tree = self.project.layerTreeRoot()
        model = QgsLayerTreeModel(layer_tree, self)
        for flag in (
            QgsLayerTreeModel.Flag.AllowNodeReorder,
            QgsLayerTreeModel.Flag.AllowNodeRename,
            QgsLayerTreeModel.Flag.AllowNodeChangeVisibility,
            QgsLayerTreeModel.Flag.ShowLegendAsTree,
            QgsLayerTreeModel.Flag.UseEmbeddedWidgets,
        ):
            model.setFlag(flag)
        model.setAutoCollapseLegendNodes(10)

        self.layer_tree_view = QgsLayerTreeView(self)
        self.layer_tree_view.setModel(model)
        # The Qt 6 Windows style barely shows the selected row (none once the tree loses focus):
        # always highlight the selected layer in blue.
        theme.bind(self.layer_tree_view, LAYER_TREE_STYLE)
        self.layer_panel_menu = LayerPanelMenu(self.layer_tree_view, self.map_canvas, self.main_controller)
        self.layer_tree_view.setMenuProvider(self.layer_panel_menu)

        # add group action
        action_add_group = QAction(self.tr("Add Group"), self)
        action_add_group.setIcon(get_icon("mActionAddGroup.svg"))
        action_add_group.setToolTip("Thêm nhóm")
        action_add_group.triggered.connect(self.layer_tree_view.defaultActions().addGroup)

        # expand / collapse tool buttons
        action_expand_all = QAction(self.tr("Expand All"), self)
        action_expand_all.setIcon(get_icon("mActionExpandTree.svg"))
        action_expand_all.setToolTip("Mở rộng tất cả")
        action_expand_all.triggered.connect(self.layer_tree_view.expandAllNodes)

        action_collapse_all = QAction(self.tr("Collapse All"), self)
        action_collapse_all.setIcon(get_icon("mActionCollapseTree.svg"))
        action_collapse_all.setToolTip("Thu gọn tất cả")
        action_collapse_all.triggered.connect(self.layer_tree_view.collapseAllNodes)

        toolbar = QToolBar()
        toolbar.setIconSize(QSize(24, 24))
        toolbar.addAction(action_add_group)
        toolbar.addAction(action_expand_all)
        toolbar.addAction(action_collapse_all)
        toolbar.addAction(self.menu_bar_.remove_lyr_act)

        vbox = QVBoxLayout()
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)
        vbox.addWidget(toolbar)
        vbox.addWidget(self.layer_tree_view)

        w = QWidget()
        w.setLayout(vbox)
        self.layer_panel_widget.setWidget(w)
        self.addDockWidget(LEFT, self.layer_panel_widget)
        self.layer_tree_map_canvas_bridge = QgsLayerTreeMapCanvasBridge(layer_tree, self.map_canvas, self)

        # Tạo action cho phép đóng mở widget này
        self.menu_bar_.view_menu.addSeparator()
        show_layer_panel_action = self.layer_panel_widget.toggleViewAction()
        show_layer_panel_action.setText("Bảng điều khiển layer")
        self.menu_bar_.add_view_action(show_layer_panel_action)

    def create_overview(self):
        self.overview_widget = QgsDockWidget("Tổng quan", self)
        self.overview_widget.setObjectName("OverviewWidget")
        self.overview_widget.setAllowedAreas(LEFT_RIGHT)

        overview = QgsMapOverviewCanvas(self.overview_widget, self.map_canvas)
        overview.setBackgroundColor(QColor(Qt.GlobalColor.white))
        overview.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        self.overview_widget.setWidget(overview)
        self.overview_canvas = overview

        overview.setMinimumHeight(OVERVIEW_MIN_HEIGHT)  # a saved layout left it ~40 px high
        self.addDockWidget(LEFT, self.overview_widget)
        self.layer_tree_map_canvas_bridge.setOverviewCanvas(overview)
        self.overview_sync = OverviewSync(
            self.project, self.layer_tree_map_canvas_bridge, self.map_canvas, overview, self)
        self.overview_marker = ViewMarker(overview)  # frame never vanishes when zoomed in far
        # Tạo Action cho phép đóng mở widget này
        show_overview_action = self.overview_widget.toggleViewAction()
        show_overview_action.setText("Cửa sổ tổng quan")
        self.menu_bar_.add_view_action(show_overview_action)

    def create_status_bar(self):
        self.qgs_status_bar = QgsStatusBar(self.mainStatusBar)
        self.mainStatusBar.addPermanentWidget(self.qgs_status_bar)

        progress_bar = QProgressBar(self.qgs_status_bar)
        progress_bar.setObjectName("ProgressBar")
        progress_bar.setMinimumWidth(200)
        progress_bar.setMaximumHeight(18)
        progress_bar.hide()
        self.qgs_status_bar.addPermanentWidget(progress_bar)

        def render_starting():
            if not progress_bar.isVisible():
                progress_bar.show()
            progress_bar.setMaximum(0)
            progress_bar.setValue(-1)

        def canvas_refreshed():
            progress_bar.reset()
            progress_bar.hide()

        self.map_canvas.renderStarting.connect(render_starting)
        self.map_canvas.mapCanvasRefreshed.connect(canvas_refreshed)

        self.scale_widget = ScaleWidget(self.qgs_status_bar, self.map_canvas)
        self.map_canvas.scaleChanged.connect(self.scale_widget.set_scale)
        self.qgs_status_bar.addPermanentWidget(self.scale_widget)

        self.coordinate_widget = CoordinateWidget(self.qgs_status_bar, self.map_canvas)
        self.qgs_status_bar.addPermanentWidget(self.coordinate_widget)

    def create_cad_widget(self):
        self.advanced_digitizing_dock_widget = QgsAdvancedDigitizingDockWidget(self.map_canvas, self)

        cad_dock_widget = QDockWidget("Công cụ vẽ đối tượng", self)
        cad_dock_widget.setObjectName("AdvancedDigitizingTools")
        cad_dock_widget.setWidget(self.advanced_digitizing_dock_widget)
        cad_dock_widget.setAllowedAreas(LEFT_RIGHT)

        self.addDockWidget(LEFT, cad_dock_widget)
        cad_dock_widget.hide()

        # Tạo action cho phép đóng mở widget này
        show_advanced_digitizing_act = cad_dock_widget.toggleViewAction()
        show_advanced_digitizing_act.setText("Công cụ vẽ đối tượng")
        self.menu_bar_.add_view_action(show_advanced_digitizing_act)

    def create_canvas_tools(self):
        canvas, mb, bar = self.map_canvas, self.menu_bar_, self.message_bar
        self.tool_zoom_in = QgsMapToolZoom(canvas, False)
        self.tool_zoom_in.setAction(mb.zoom_in_act)
        self.tool_zoom_out = QgsMapToolZoom(canvas, True)
        self.tool_zoom_out.setAction(mb.zoom_out_act)
        self.tool_pan_map = QgsMapToolPan(canvas)
        self.tool_pan_map.setAction(mb.pan_map_act)
        cad = self.advanced_digitizing_dock_widget
        self.tool_add_point_feature = maptools.create_add_feature_tool(canvas, cad, "Point", bar)
        self.tool_add_line_feature = maptools.create_add_feature_tool(canvas, cad, "Line", bar)
        self.tool_add_polygon_feature = maptools.create_add_feature_tool(canvas, cad, "Polygon", bar)
        # Identify tool that can also select / move / edit annotations (see maptools/cursor_tool.py).
        self.tool_identify_feature = CursorTool(canvas)
        # Set cursor to default pointer instead of cross cursor
        self.tool_identify_feature.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
        self.tool_identify_feature.setAction(mb.cursor_click_act)
        self.tool_measure_dist = maptools.create_measure_tool(canvas, False)
        self.tool_measure_area = maptools.create_measure_tool(canvas, True)
        self.tool_add_text_annotation = maptools.create_text_annotation_tool(canvas)
        self.tool_tag_counting = maptools.create_tag_annotation_tool(canvas)
        # Modify tools of the "Tạo đối tượng" panel (not in the C++ app).
        self.tool_select_features = SelectFeatureTool(canvas)
        self.tool_vertex_edit = VertexEditTool(canvas)
        self.tool_move_feature = MoveFeatureTool(canvas)
        self.tool_select_features.delete_requested.connect(self.delete_selected_features)

    # -------------------------------------------------------------- toolbars
    def create_view_tool_bar(self):
        view_tool_bar = QToolBar("Điều khiển nhìn", self)
        view_tool_bar.setObjectName("ViewToolBar")
        self.addToolBar(view_tool_bar)

        self.transparent_sdr = QSlider(Qt.Orientation.Horizontal, view_tool_bar)
        self.transparent_sdr.setToolTip("Điều chỉnh độ trong suốt")
        self.transparent_sdr.setSizePolicy(Fixed, Fixed)
        self.transparent_sdr.setRange(0, 100)
        self.transparent_sdr.setValue(100)

        mb = self.menu_bar_
        view_tool_bar.addAction(mb.cursor_click_act)
        view_tool_bar.addAction(mb.pan_map_act)
        view_tool_bar.addAction(mb.zoom_in_act)
        view_tool_bar.addAction(mb.zoom_out_act)
        view_tool_bar.addAction(mb.fit_view_act)
        view_tool_bar.addWidget(self.transparent_sdr)

        transparent_ledr = _value_edit("100%", "Độ trong suốt", QSize(48, 18), view_tool_bar)
        view_tool_bar.addWidget(transparent_ledr)

        def on_transparency(value: int):
            transparent_ledr.setText(f"{value}%")
            layer = self.active_layer()
            if isinstance(layer, QgsVectorLayer):
                layer.setOpacity(value * 0.01)
                layer.triggerRepaint()
            elif isinstance(layer, QgsRasterLayer):
                layer.renderer().setOpacity(value * 0.01)
                layer.triggerRepaint()

        self.transparent_sdr.valueChanged.connect(on_transparency)

    def create_data_tool_bar(self):
        data_tool_bar = QToolBar("Dữ liệu", self)
        data_tool_bar.setObjectName("DataToolBar")
        self.addToolBar(data_tool_bar)
        data_tool_bar.addAction(self.menu_bar_.add_vector_lyr_act)
        data_tool_bar.addAction(self.menu_bar_.add_raster_lyr_act)

    def create_vector_tool_bar(self):
        tb = QToolBar("Vector", self)
        tb.setObjectName("VectorToolBar")
        self.addToolBar(tb)
        vector_menu = self.menu_bar_.vector_menu

        # Toggle (the C++ button only started editing): pressed while a vector layer is being edited.
        start_editing_act = QAction(get_icon("StartEditing.svg"), "Bật/tắt chỉnh sửa", tb)
        start_editing_act.setCheckable(True)
        self.toggle_editing_act = start_editing_act
        tb.addAction(start_editing_act)
        vector_menu.addSeparator()
        vector_menu.addAction(start_editing_act)

        # ArcGIS-style "Create Features": opens the target-layer panel; choosing a layer there edits it.
        self.create_features_act = QAction(get_icon("CreateFeatures.png"), "Tạo đối tượng", tb)
        self.create_features_act.setCheckable(True)
        self.create_features_act.setToolTip("Tạo đối tượng: chọn lớp cần vẽ / sửa")
        tb.addAction(self.create_features_act)
        vector_menu.addAction(self.create_features_act)
        self.create_features_panel = CreateFeaturesPanel(self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.create_features_panel)
        self.create_features_panel.hide()
        self.create_features_act.toggled.connect(self.create_features_panel.setVisible)
        self.create_features_panel.visibilityChanged.connect(self._create_features_panel_visibility)
        self.create_features_panel.layer_chosen.connect(self.start_creating)
        self.add_feature_acts: dict = {}
        self.create_edit_actions()

        save_editing_act = QAction(get_icon("SaveEditing.svg"), "Lưu thay đổi", tb)
        tb.addAction(save_editing_act)
        vector_menu.addAction(save_editing_act)

        # Undo / redo of the edited layer (not in the C++ app): its edit buffer keeps every change.
        self.undo_act = QAction(get_icon("mActionUndo.svg"), "Hoàn tác", tb)
        self.undo_act.setShortcut(QKeySequence.StandardKey.Undo)
        self.redo_act = QAction(get_icon("mActionRedo.svg"), "Làm lại", tb)
        self.redo_act.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        for act, tip in ((self.undo_act, "Hoàn tác thay đổi vừa làm (Ctrl+Z)"),
                         (self.redo_act, "Làm lại thay đổi vừa hoàn tác (Ctrl+Y)")):
            act.setToolTip(tip)
            act.setEnabled(False)
            tb.addAction(act)
            vector_menu.addAction(act)
            self.addAction(act)  # the shortcut works wherever the focus is in the main window
        self.undo_act.triggered.connect(lambda *_: self._undo_redo(undo=True))
        self.redo_act.triggered.connect(lambda *_: self._undo_redo(undo=False))
        self._undo_stack = None

        # Differs from the C++ app: these buttons open "Tạo lớp mới" (name, file / temporary, CRS, fields);
        # the new layer can be drawn on right away.
        self.add_tools = {
            Qgis.GeometryType.Point: self.tool_add_point_feature,
            Qgis.GeometryType.Line: self.tool_add_line_feature,
            Qgis.GeometryType.Polygon: self.tool_add_polygon_feature,
        }
        for icon, text, geom in (
            ("AddPoint.svg", "Thêm đối tượng điểm", Qgis.GeometryType.Point),
            ("AddLine.svg", "Thêm đối tượng đường", Qgis.GeometryType.Line),
            ("AddPolygon.svg", "Thêm đối tượng vùng", Qgis.GeometryType.Polygon),
        ):
            act = QAction(get_icon(icon), text, tb)
            act.setToolTip(f"{text}: tạo lớp mới (tên, nơi lưu, hệ tọa độ, trường thuộc tính)")
            tb.addAction(act)
            vector_menu.addAction(act)
            self.add_feature_acts[geom] = act
            act.triggered.connect(lambda _c=False, g=geom: self.new_geometry_layer(g))

        start_editing_act.triggered.connect(self._toggle_editing)
        save_editing_act.triggered.connect(self._save_editing)
        self.sync_editing_state()
        # The C++ "Chọn đối tượng" / "Xóa đối tượng" buttons were removed: selecting and deleting
        # features is done with the Chọn / Xóa tools of the "Tạo đối tượng" panel.

    # ------------------------------------------------------------ undo / redo
    def _watch_undo_stack(self, layer):
        stack = layer.undoStack() if layer is not None else None
        if stack is not self._undo_stack:
            if self._undo_stack is not None:
                try:
                    self._undo_stack.indexChanged.disconnect(self._update_undo_actions)
                except (TypeError, RuntimeError):
                    pass
            self._undo_stack = stack
            if stack is not None:
                stack.indexChanged.connect(self._update_undo_actions)
        self._update_undo_actions()

    def _update_undo_actions(self, *_):
        stack = self._undo_stack
        try:
            can_undo, can_redo = (stack.canUndo(), stack.canRedo()) if stack is not None else (False, False)
            undo_text, redo_text = (stack.undoText(), stack.redoText()) if stack is not None else ("", "")
        except RuntimeError:  # layer deleted
            self._undo_stack, can_undo, can_redo, undo_text, redo_text = None, False, False, "", ""
        self.undo_act.setEnabled(can_undo)
        self.redo_act.setEnabled(can_redo)
        self.undo_act.setToolTip("Hoàn tác" + (f": {undo_text}" if undo_text else "") + " (Ctrl+Z)")
        self.redo_act.setToolTip("Làm lại" + (f": {redo_text}" if redo_text else "") + " (Ctrl+Y)")

    def _undo_redo(self, undo: bool):
        layer = self.vector_layer_editing()
        if layer is None:
            return
        stack = layer.undoStack()
        if undo and stack.canUndo():
            stack.undo()
        elif not undo and stack.canRedo():
            stack.redo()
        layer.triggerRepaint()

    # ------------------------------------------------------------ saving
    @staticmethod
    def commit_error_text(layer) -> str:
        """Why commitChanges() failed, in a few words (the provider's messages, without the summary lines)."""
        lines = [line.strip() for line in layer.commitErrors() if line.strip()]
        detail = [line for line in lines if not line.endswith(":") and not line.startswith(("ERROR:", "SUCCESS:"))]
        text = "; ".join(detail or lines)
        return text[:400] + ("..." if len(text) > 400 else "")

    def _commit(self, title: str, vlayer, stop_editing: bool) -> bool:
        if vlayer.commitChanges(stop_editing):
            text = "Đã lưu thay đổi"
            if vlayer.providerType() == "memory":
                # Temporary layers ("Thêm đối tượng điểm/đường/vùng") live in memory only.
                self._push(title, f"{text} vào lớp tạm \"{vlayer.name()}\" (chỉ trong bộ nhớ, đóng phần mềm sẽ mất): "
                           "nhấn chuột phải lên lớp → Export để lưu ra file.", Qgis.MessageLevel.Warning)
            else:
                self._push(title, text, Qgis.MessageLevel.Info)
            return True
        self._push(title, "Lưu thất bại: " + self.commit_error_text(vlayer), Qgis.MessageLevel.Critical)
        return False

    def _push(self, title: str, text: str, level: Qgis.MessageLevel):
        layout = getattr(self, "modern_layout", None)
        if layout is not None and layout.modern:
            kind = {Qgis.MessageLevel.Success: "success", Qgis.MessageLevel.Warning: "warning",
                    Qgis.MessageLevel.Critical: "error"}.get(level, "info")
            layout.toast(title, text, kind, max(0, message_timeout()) * 1000)  # 0: giữ đến khi đóng, như thanh thông báo
            return
        self.message_bar.pushMessage(title, text, level, message_timeout())

    def _toggle_editing(self, checked: bool):
        if checked:
            self._start_editing()
        else:
            self._stop_editing()
            if self.vector_layer_editing() is None:  # not cancelled
                self._edit_session = False
        self.sync_editing_state()

    def _stop_editing(self):
        """Leave edit mode; ask what to do with unsaved changes (Cancel keeps editing)."""
        vlayer = self.vector_layer_editing()
        if vlayer is None:
            return
        if not vlayer.isModified():
            vlayer.rollBack()  # nothing to save: just leave edit mode
            return
        title = "Tắt chỉnh sửa"
        result = QMessageBox.question(
            self,
            title,
            f"Layer \"{vlayer.name()}\" có thay đổi chưa lưu. Bạn có muốn lưu lại các thay đổi không?",
            Btn.Yes | Btn.No | Btn.Cancel,
        )
        if result == Btn.Yes:
            self._commit(title, vlayer, stop_editing=True)
        elif result == Btn.No:
            vlayer.rollBack()

    def sync_editing_state(self, *_):
        """Reflect on the toggle button whether a vector layer is in edit mode, and which one."""
        act = getattr(self, "toggle_editing_act", None)
        if act is None:
            return
        layer = self.vector_layer_editing()
        # The edit session (pencil) can be on before any layer is edited: the layer is then picked in
        # "Tạo đối tượng". A layer leaving edit mode ends the session, unless only switching layers.
        was_editing, self._was_editing = getattr(self, "_was_editing", False), layer is not None
        if layer is not None:
            self._edit_session = True
        elif was_editing and not getattr(self, "_switching_layer", False):
            self._edit_session = False
        session = getattr(self, "_edit_session", False)
        act.blockSignals(True)
        act.setChecked(session)
        act.blockSignals(False)
        if layer is not None:
            act.setToolTip(f"Đang chỉnh sửa: {layer.name()} — bấm để tắt chỉnh sửa")
        elif session:
            act.setToolTip("Đang chỉnh sửa: chọn lớp trong bảng Tạo đối tượng — bấm để tắt chỉnh sửa")
        else:
            act.setToolTip("Bật chỉnh sửa")
        self.create_features_panel.refresh(layer)
        if hasattr(self, "undo_act"):
            self._watch_undo_stack(layer)
        # "Tạo đối tượng" only works inside an edit session; its tools need an edited layer.
        self.create_features_act.setEnabled(session)
        for act in getattr(self, "edit_actions", {}).values():
            act.setEnabled(layer is not None)
        edit_tools = [getattr(self, n, None) for n in ("tool_select_features", "tool_vertex_edit", "tool_move_feature")]
        for tool in filter(None, edit_tools):
            tool.set_layer(layer)
        drawing_or_editing = edit_tools + [self.add_tools.get(g) for g in getattr(self, "add_tools", {})]
        if layer is None and self.map_canvas.mapTool() in [t for t in drawing_or_editing if t is not None]:
            self.map_canvas.setMapTool(self.tool_identify_feature)
        if not session:  # stopping editing ends "Tạo đối tượng" too
            self.create_features_panel.hide()

    def _create_features_panel_visibility(self, visible: bool):
        self.create_features_act.blockSignals(True)
        self.create_features_act.setChecked(visible)
        self.create_features_act.blockSignals(False)

    def start_creating(self, layer: QgsVectorLayer):
        """Create Features: make `layer` the edited layer and activate the tool for its geometry type."""
        tool = self.add_tools.get(layer.geometryType())
        if tool is None:
            self._push("Tạo đối tượng", "Lớp không có hình học (điểm/đường/vùng)", Qgis.MessageLevel.Warning)
            return
        if self._begin_editing(layer):
            self.map_canvas.setMapTool(tool)

    def _begin_editing(self, layer: QgsVectorLayer) -> bool:
        """Make `layer` the edited layer (only one at a time) and the current layer. False if refused."""
        current = self.vector_layer_editing()
        if current is not None and current.id() != layer.id():
            # Only one layer is edited at a time: close the current session first (asks about changes).
            self._switching_layer = True
            try:
                self._stop_editing()
            finally:
                self._switching_layer = False
            if current.isEditable():
                self.sync_editing_state()
                return False  # Cancel: keep editing the current layer
        if not layer.isEditable() and not layer.startEditing():
            self._push("Tạo đối tượng", f"Không thể mở chỉnh sửa lớp {layer.name()}", Qgis.MessageLevel.Critical)
            return False
        self.layer_tree_view.setCurrentLayer(layer)
        self.map_canvas.setCurrentLayer(layer)
        self.sync_editing_state()
        return True

    def _target_layer(self, title: str) -> QgsVectorLayer | None:
        """The edited layer, or else the layer picked in the "Tạo đối tượng" panel (then edited)."""
        layer = self.vector_layer_editing()
        if layer is not None:
            return layer
        picked = self.create_features_panel.picked_layer()
        if picked is None:
            self._push(title, "Hãy chọn lớp trong bảng Tạo đối tượng", Qgis.MessageLevel.Warning)
            return None
        return picked if self._begin_editing(picked) else None

    def _watch_layers(self, layers):
        for layer in layers:
            if isinstance(layer, QgsVectorLayer):
                layer.editingStarted.connect(self.sync_editing_state)
                layer.editingStopped.connect(self.sync_editing_state)
                layer.nameChanged.connect(self.sync_editing_state)
        self.sync_editing_state()

    def _start_editing(self):
        title = "Mở chỉnh sửa"
        if self.vector_layer_editing() is not None:
            self._push(
                title, "Tồn tại một vector layer đang sửa. Đóng chỉnh sửa trước khi tiếp tục", Qgis.MessageLevel.Warning
            )
            return
        vlayer = self.active_layer()
        if isinstance(vlayer, QgsVectorLayer) and vlayer.isSpatial():
            if not vlayer.startEditing():
                self._push(title, "Thất bại", Qgis.MessageLevel.Critical)
            return
        # No vector layer selected (e.g. a raster): open the session; the layer is picked in the panel.
        if not any(
            isinstance(l, QgsVectorLayer) and l.isSpatial() for l in self.project.mapLayers().values()
        ):
            self._push(title, "Chưa có lớp vector nào để chỉnh sửa", Qgis.MessageLevel.Warning)
            return
        self._edit_session = True
        self.create_features_panel.show()
        self._push(title, "Chọn lớp cần sửa trong bảng Tạo đối tượng", Qgis.MessageLevel.Info)

    def _save_editing(self, *_):
        title = "Lưu thay đổi"
        vlayer = self.vector_layer_editing()
        if vlayer is None:
            self._push(title, "Không có vector layer nào đang chỉnh sửa", Qgis.MessageLevel.Warning)
            return

        result = QMessageBox.question(
            self, title, "Bạn có muốn lưu lại các thay đổi không?", Btn.Yes | Btn.No | Btn.Cancel
        )
        # The layer stays in edit mode after saving or discarding (the C++ left it: drawing on needed the
        # pencil again).
        if result == Btn.Yes:
            if not vlayer.isModified():
                self._push(title, "Không có thay đổi nào để lưu", Qgis.MessageLevel.Info)
            else:
                self._commit(title, vlayer, stop_editing=False)
        elif result == Btn.No:
            vlayer.rollBack(False)
            vlayer.triggerRepaint()
            self._push(title, "Đã bỏ các thay đổi chưa lưu", Qgis.MessageLevel.Info)
        self._update_undo_actions()

    # ------------------------------------------------- create / modify features
    def create_edit_actions(self):
        """Vẽ | Chọn | Sửa đỉnh | Di chuyển | Thuộc tính | Xóa, in the "Tạo đối tượng" panel."""
        panel_tb = self.create_features_panel.toolbar

        def action(icon: str, text: str, slot, tools=()) -> QAction:
            act = QAction(get_icon(icon), text, panel_tb)
            act.setToolTip(text)
            panel_tb.addAction(act)
            act.triggered.connect(lambda _c=False: slot())
            if tools:
                act.setCheckable(True)
                for tool in tools:  # the action follows the tool (checked while it is the canvas tool)
                    tool.setAction(act)
            return act

        add_tools = (self.tool_add_point_feature, self.tool_add_line_feature, self.tool_add_polygon_feature)
        self.edit_actions = {
            "draw": action("mActionCapturePoint.svg", "Vẽ đối tượng mới", self._resume_drawing, add_tools),
            "select": action("mActionSelectRectangle.svg", "Chọn đối tượng",
                             lambda: self.activate_edit_tool(self.tool_select_features), [self.tool_select_features]),
            "vertex": action("mActionVertexTool.svg", "Sửa đỉnh",
                             lambda: self.activate_edit_tool(self.tool_vertex_edit), [self.tool_vertex_edit]),
            "move": action("mActionMoveFeature.svg", "Di chuyển đối tượng",
                           lambda: self.activate_edit_tool(self.tool_move_feature), [self.tool_move_feature]),
            "attributes": action("mActionFormView.svg", "Sửa thuộc tính đối tượng đang chọn",
                                 self.edit_selected_attributes),
            "delete": action("mActionDeleteSelected.svg", "Xóa đối tượng đang chọn (Delete)",
                             self.delete_selected_features),
        }

    def _edited_layer_or_warn(self, title: str) -> QgsVectorLayer | None:
        layer = self.vector_layer_editing()
        if layer is None:
            self._push(title, "Chưa bật chỉnh sửa lớp nào", Qgis.MessageLevel.Warning)
        return layer

    def activate_edit_tool(self, tool):
        layer = self._target_layer("Chỉnh sửa")
        if layer is None:
            if tool.action() is not None:
                tool.action().setChecked(False)
            return
        tool.set_layer(layer)
        self.map_canvas.setCurrentLayer(layer)
        self.map_canvas.setMapTool(tool)

    def _resume_drawing(self):
        layer = self._target_layer("Vẽ đối tượng mới")
        if layer is None:
            self.edit_actions["draw"].setChecked(False)
            return
        self.start_creating(layer)

    def edit_selected_attributes(self):
        title = "Sửa thuộc tính"
        layer = self._edited_layer_or_warn(title)
        if layer is None:
            return
        ids = layer.selectedFeatureIds()
        if len(ids) != 1:
            self._push(title, "Hãy chọn đúng một đối tượng (công cụ Chọn)", Qgis.MessageLevel.Warning)
            return
        fid = ids[0]
        feature = layer.getFeature(fid)
        fields = layer.fields()
        if not fields.count():
            self._push(title, "Lớp không có thuộc tính", Qgis.MessageLevel.Info)
            return
        dialog = add_minimize_button(EditAttributeDialog(self, QgsFeature(feature), title))
        if not dialog.exec():
            return
        changes = {}
        for i, field in enumerate(fields):
            text = dialog.feature.attribute(i)
            value = None if text in ("", None) else text
            if value is not None:
                try:
                    value = field.convertCompatible(value)
                except (ValueError, TypeError):
                    self._push(
                        title, f"Giá trị không hợp lệ cho trường {field.name()}: {text}", Qgis.MessageLevel.Critical
                    )
                    return
            if value != feature.attribute(i):
                changes[i] = value
        if changes:
            layer.beginEditCommand(title)
            layer.changeAttributeValues(fid, changes, {i: feature.attribute(i) for i in changes})
            layer.endEditCommand()
            self._push(title, "Đã cập nhật thuộc tính", Qgis.MessageLevel.Info)

    def delete_selected_features(self):
        title = "Xóa đối tượng"
        layer = self._edited_layer_or_warn(title)
        if layer is None:
            return
        ids = layer.selectedFeatureIds()
        if not ids:
            self._push(title, "Chưa chọn đối tượng nào (công cụ Chọn)", Qgis.MessageLevel.Warning)
            return
        layer.beginEditCommand(title)
        layer.deleteFeatures(ids)
        layer.endEditCommand()
        layer.triggerRepaint()
        self._push(title, f"Đã xóa {len(ids)} đối tượng", Qgis.MessageLevel.Info)

    def create_raster_tool_bar(self):
        tb = QToolBar("Raster", self)
        tb.setObjectName("RasterToolBar")
        self.addToolBar(tb)
        size = QSize(40, 18)

        self.brightness_sdr = QSlider(Qt.Orientation.Horizontal, tb)
        self.brightness_sdr.setToolTip("Điều chỉnh độ sáng")
        theme.bind(self.brightness_sdr, _slider_style("#FBD362"), theme.modern_slider("#F5B700"))
        self.brightness_sdr.setSizePolicy(Fixed, Fixed)
        self.brightness_sdr.setRange(-255, 255)
        self.brightness_sdr.setValue(0)
        self.brightness_ledr = _value_edit("0", "Độ sáng", size, tb)

        self.contrast_sdr = QSlider(Qt.Orientation.Horizontal, tb)
        self.contrast_sdr.setToolTip("Điều chỉnh độ tương phản")
        # The C++ code sets #54BCE9 then overrides it with #86BF65; keep the effective color.
        theme.bind(self.contrast_sdr, _slider_style("#86BF65"), theme.modern_slider("#16A34A"))
        self.contrast_sdr.setSizePolicy(Fixed, Fixed)
        self.contrast_sdr.setRange(-100, 100)  # QgsBrightnessContrastFilter clamps contrast to ±100
        self.contrast_sdr.setValue(0)
        self.contrast_ledr = _value_edit("0", "Độ tương phản", size, tb)

        theme.bind(self.transparent_sdr, _slider_style("#54BCE9"), theme.modern_slider("#2563EB"))

        def on_brightness(value: int):
            self.brightness_ledr.setText(str(value))
            layer = self.active_layer()
            if isinstance(layer, QgsRasterLayer) and layer.brightnessFilter().brightness() != value:
                layer.brightnessFilter().setBrightness(value)
                layer.triggerRepaint()
                layer.emitStyleChanged()
                QgsProject.instance().setDirty(True)

        def on_contrast(value: int):
            self.contrast_ledr.setText(str(value))
            layer = self.active_layer()
            if isinstance(layer, QgsRasterLayer) and layer.brightnessFilter().contrast() != value:
                layer.brightnessFilter().setContrast(value)
                layer.triggerRepaint()
                layer.emitStyleChanged()
                QgsProject.instance().setDirty(True)

        self.brightness_sdr.valueChanged.connect(on_brightness)
        self.contrast_sdr.valueChanged.connect(on_contrast)

        tb.addWidget(self.brightness_sdr)
        tb.addWidget(self.brightness_ledr)
        tb.addWidget(self.contrast_sdr)
        tb.addWidget(self.contrast_ledr)

        mb = self.menu_bar_
        for act in (
            mb.local_cumulative_cut_stretch_act,
            mb.full_cumulative_cut_stretch_act,
            mb.local_std_dev_stretch_act,
            mb.full_std_dev_stretch_act,
            mb.local_histogram_stretch_act,
            mb.full_histogram_stretch_act,
        ):
            tb.addAction(act)

    def set_brightness_contrast_enabled(self, enabled: bool):
        for w in (self.brightness_sdr, self.brightness_ledr, self.contrast_sdr, self.contrast_ledr):
            w.setEnabled(enabled)

    def create_module_tool_bar(self):
        mb, mc = self.menu_bar_, self.main_controller
        file_menu, tool_menu = mb.file_menu, mb.tool_menu

        def file_action(icon: str, text: str, slot) -> QAction:
            act = QAction(get_icon(icon), text, file_menu)
            file_menu.addAction(act)
            self.mainToolBar.addAction(act)
            act.triggered.connect(lambda _c=False: slot())
            return act

        file_action("vGeoCatalog.svg", CATALOG_NAME, lambda: launch("vgeoint.catalog"))
        file_action("vGeoEngine.svg", ENGINE_NAME, lambda: launch("vgeoint.engine"))
        file_menu.addSeparator()
        self.mainToolBar.addSeparator()

        file_action("Settings.svg", "Cài đặt chung", mc.settings_dialog)
        metadata_act = self.get_plugin_action_by_code(T_METADATA_VIEWER)
        if metadata_act is not None:
            file_menu.addAction(metadata_act)
            self.mainToolBar.addAction(metadata_act)
        file_action("SaveAs.svg", "Export", mc.save_as)
        file_action("ExportPdf.svg", "Xuất bản đồ (PDF, GeoTIFF...)", mc.save_map_as_pdf)
        # Not in the C++ app: in the menu only, so that the classic toolbar stays as it was
        report_act = QAction(get_icon("mIconReport.svg"), "Lập báo cáo tin...", file_menu)
        report_act.triggered.connect(lambda _c=False: mc.intel_report())
        file_menu.addAction(report_act)

        file_menu.addSeparator()
        exit_act = QAction(get_icon("Exit.svg"), "Thoát", file_menu)
        file_menu.addAction(exit_act)
        exit_act.triggered.connect(self.close)

        # Vector BPlugin
        vector_bplugin_tool_bar = QToolBar("Vector bổ sung", self)
        vector_bplugin_tool_bar.setObjectName("VectorBPluginToolBar")
        self.addToolBar(vector_bplugin_tool_bar)
        for code in (V_SHAPE_FILE_CREATING, V_VECTOR_RENDER, V_VECTOR_LABELING):
            act = self.get_plugin_action_by_code(code)
            if act is not None:
                vector_bplugin_tool_bar.addAction(act)

        # Raster BPlugin
        raster_bplugin_tool_bar = QToolBar("Raster bổ sung", self)
        raster_bplugin_tool_bar.setObjectName("RasterBPluginToolBar")
        self.addToolBar(raster_bplugin_tool_bar)
        for icon, text, slot in (
            ("BrightnessContrast.svg", "Độ sáng/ Độ tương phản", mc.brightness_contrast),
            ("ColorComposite.svg", "Tổ hợp màu", mc.color_composite),
            ("ColorSpace.svg", "Chuyển đổi không gian màu", mc.color_space_convertion),
            ("ImageFilter.svg", "Lọc ảnh", mc.image_filter),
            ("SplitImage.svg", "Tách kênh ảnh", mc.image_split),
            ("ConcatenateImages.svg", "Gộp kênh ảnh", mc.image_concatenating),
            ("BandMath.svg", "Tính toán trên ảnh", mc.band_math),
            ("ChangeDetection.svg", "Phát hiện thay đổi", mc.change_detection),
            ("LandCoverChange.svg", "Phát hiện biến động", mc.motion_detection),
        ):
            act = QAction(get_icon(icon), text, tool_menu)
            act.triggered.connect(lambda _c=False, s=slot: s())
            raster_bplugin_tool_bar.addAction(act)

        # Annotation BPlugin
        anno_tb = QToolBar("Ghi chú", self)
        anno_tb.setObjectName("AnnotationBPluginToolBar")
        self.addToolBar(anno_tb)

        def anno_action(icon: str, text: str, slot, tool=None) -> QAction:
            act = QAction(get_icon(icon), text, anno_tb)
            tool_menu.addAction(act)
            anno_tb.addAction(act)
            if tool is not None:
                tool.setAction(act)
            act.triggered.connect(lambda _c=False: slot())
            return act

        anno_action(
            "TextAnnotation/Insert.svg",
            "Chèn ghi chú văn bản",
            lambda: self.map_canvas.setMapTool(self.tool_add_text_annotation),
            self.tool_add_text_annotation,
        )
        anno_action(
            "TextAnnotation/TagCounting.svg",
            "Chèn Tag đếm đối tượng",
            lambda: self.map_canvas.setMapTool(self.tool_tag_counting),
            self.tool_tag_counting,
        )
        anno_action("TextAnnotation/TagCountingSetting.svg", "Cấu hình Tag đếm đối tượng", mc.tag_annotation_setting)
        anno_action("TextAnnotation/Remove.svg", "Xóa ghi chú", self._remove_selected_annotations)
        anno_action("TextAnnotation/Manager.svg", "Quản lý ghi chú", mc.annotation_manager)
        act = self.get_plugin_action_by_code(T_ANNOTATION_MANAGER)
        if act is not None:
            anno_tb.addAction(act)

        # Measure BPlugin
        measure_tb = QToolBar("Đo đạc", self)
        measure_tb.setObjectName("MeasureBPluginToolBar")
        self.addToolBar(measure_tb)

        measure_distance_act = QAction(get_icon("MeasureDistance.svg"), "Đo độ dài", measure_tb)
        measure_distance_act.triggered.connect(lambda *_: self.map_canvas.setMapTool(self.tool_measure_dist))
        measure_area_act = QAction(get_icon("MeasureArea.svg"), "Đo diện tích", measure_tb)
        measure_area_act.triggered.connect(lambda *_: self.map_canvas.setMapTool(self.tool_measure_area))
        tool_menu.addSeparator()
        tool_menu.addAction(measure_distance_act)
        tool_menu.addAction(measure_area_act)
        measure_tb.addAction(measure_distance_act)
        measure_tb.addAction(measure_area_act)
        self.tool_measure_dist.setAction(measure_distance_act)
        self.tool_measure_area.setAction(measure_area_act)

        # Help Toolbar
        help_tb = QToolBar("Trợ giúp", self)
        help_tb.setObjectName("HelpToolBar")
        self.addToolBar(help_tb)
        help_tb.addAction(mb.information_act)
        help_tb.addAction(mb.contact_act)
        help_tb.addAction(mb.help_act)

    def _remove_selected_annotations(self):
        for item in self.map_canvas.scene().selectedItems():
            if isinstance(item, QgsMapCanvasAnnotationItem):
                self.project.annotationManager().removeAnnotation(item.annotation())

    # ----------------------------------------------------------- connections
    def create_connections(self):
        mb, mc = self.menu_bar_, self.main_controller

        # Kết nối này để cập nhật tỉ lệ và hệ tọa độ khi có sự thay đổi
        self.project.crsChanged.connect(mc.update_crs)

        connections = {
            # Project management
            mb.new_project_act: mc.new_project,
            mb.open_project_act: mc.open_project,
            mb.save_project_act: mc.save_project,
            mb.save_project_as_act: mc.save_project_as,
            mb.open_vector_file_act: mc.add_vector,
            mb.open_raster_file_act: mc.add_raster,
            # View menu
            mb.fit_view_act: self.map_canvas.zoomToFullExtent,
            mb.zoom_in_act: lambda: self.map_canvas.setMapTool(self.tool_zoom_in),
            mb.zoom_out_act: lambda: self.map_canvas.setMapTool(self.tool_zoom_out),
            mb.pan_map_act: lambda: self.map_canvas.setMapTool(self.tool_pan_map),
            mb.cursor_click_act: lambda: self.map_canvas.setMapTool(self.tool_identify_feature),
            # Layer menu
            mb.add_vector_lyr_act: mc.add_vector,
            mb.add_raster_lyr_act: mc.add_raster,
            mb.remove_lyr_act: mc.remove_layer,
            # Raster menu
            mb.local_cumulative_cut_stretch_act: mc.local_cumulative_cut_stretch,
            mb.full_cumulative_cut_stretch_act: mc.full_cumulative_cut_stretch,
            mb.local_std_dev_stretch_act: mc.local_std_dev_stretch,
            mb.full_std_dev_stretch_act: mc.full_std_dev_stretch,
            mb.local_histogram_stretch_act: mc.local_histogram_stretch,
            mb.full_histogram_stretch_act: mc.full_histogram_stretch,
            mb.color_composite_act: mc.color_composite,
            mb.band_math_act: mc.band_math,
            mb.brightness_contrast_act: mc.brightness_contrast,
            # Tool menu
            mb.image_filter_act: mc.image_filter,
            mb.image_split_act: mc.image_split,
            mb.format_conversion_act: mc.format_conversion,
            mb.color_space_convertion_act: mc.color_space_convertion,
            mb.image_enhancement_act: mc.image_enhancement,
            mb.pca_act: mc.pca,
            mb.change_detection_act: mc.change_detection,
            mb.motion_detection_act: mc.motion_detection,
            mb.object_tracking_act: mc.object_tracking,
            mb.image_concatenating_act: mc.image_concatenating,
            mb.view_metadata_act: mc.view_metadata,
            mb.ship_detection_act: mc.ship_detection,
            mb.ship_tracking_act: mc.ship_tracking,
            mb.vehicle_tracking_act: mc.vehicle_tracking,
            mb.building_segmentation_act: mc.building_segmentation,
            mb.water_extraction_act: mc.water_extraction,
            mb.tank_detection_act: mc.tank_detection,
            mb.image_blending_act: mc.image_blending,
            mb.auto_classification_act: mc.auto_classification,
            mb.google_earth_engine_act: mc.google_earth_engine,
            mb.free_imagery_act: mc.free_imagery,
            mb.sea_monitor_act: mc.sea_monitor,
            mb.flood_monitor_act: mc.flood_monitor,
            mb.fire_monitor_act: mc.fire_monitor,
            mb.construction_monitor_act: mc.construction_monitor,
            mb.watches_act: mc.watches,
            mb.alert_zones_act: mc.alert_zones,
            mb.target_book_act: mc.target_book,
            mb.unit_list_act: mc.unit_list,
            mb.bases_act: mc.bases,
            mb.infrastructure_act: mc.infrastructure,
            mb.critical_act: mc.critical,
            mb.similar_act: mc.similar,
            mb.ground_change_act: mc.ground_change,
            mb.offline_act: mc.offline,
            mb.compare_act: mc.compare_images,
            mb.yearly_images_act: mc.yearly_images,
            mb.coordinates_act: mc.coordinates,
            mb.terrain_act: mc.terrain,
            mb.posts_act: mc.posts,
            mb.route_act: mc.route,
            mb.landing_act: mc.landing,
            mb.accuracy_act: mc.accuracy,
            mb.uav_trajectory_act: mc.uav_trajectory,
            mb.object_tank_act: mc.object_tank,
            mb.object_aircraft_act: mc.object_aircraft,
            mb.satellite_trajectory_act: mc.satellite_trajectory,
            mb.annotation_manager_act: mc.annotation_manager,
            # Help menu
            mb.information_act: self._show_information,
            mb.contact_act: self._show_contact,
            mb.help_act: lambda: None,  # Chưa xây dựng
        }
        for action, slot in connections.items():
            # Drop the `checked` argument so slots with optional parameters are called with defaults.
            action.triggered.connect(lambda _checked=False, s=slot: s())
        for key, action in mb.basemap_acts.items():
            action.triggered.connect(lambda _checked=False, k=key: mc.add_basemap(k))

        # Vector menu: highlight the identified feature
        self.tool_identify_feature.featureIdentified[QgsFeature].connect(self._feature_identified)

        # Plugins
        for action, plugin in self.plugins.values():
            plugin.complete.connect(lambda p=plugin: self.main_controller.add_output_files(p))
            if action is not None:
                action.triggered.connect(lambda _c=False, p=plugin: self._show_plugin(p))

        # Kết nối này đảm bảo khi thêm anno Project nó sẽ xuất hiện trên MapCanvas
        self.project.annotationManager().annotationAdded.connect(self.annotation_created)
        self.project.annotationManager().annotationAboutToBeRemoved.connect(self.annotation_about_to_be_removed)

        # Kết nối sự thay đổi current layer trên LayerTreeView (Layer Panel)
        self.layer_tree_view.currentLayerChanged.connect(self._current_layer_changed)

        # Keep the edit toggle in sync with layers entering/leaving edit mode or being removed.
        self.project.layersAdded.connect(self._watch_layers)
        self.project.layersRemoved.connect(self._layers_removed)
        self._watch_layers(self.project.mapLayers().values())

    def _layers_removed(self, _ids):
        # Run after the removal has finished, so the removed layers are gone from the project.
        QTimer.singleShot(0, self.sync_editing_state)

    def _feature_identified(self, f: QgsFeature):
        if self.rubber_band is None:
            s = settings()
            self.rubber_band = QgsRubberBand(self.map_canvas, Qgis.GeometryType.Polygon)
            self.rubber_band.setWidth(int(s.value("RubberBand/Width", 6)))
            fill = QColor(
                int(s.value("RubberBand/FillRed", 0)),
                int(s.value("RubberBand/FillGreen", 255)),
                int(s.value("RubberBand/FillBlue", 255)),
                50,
            )
            stroke = QColor(
                int(s.value("RubberBand/StrokeRed", 0)),
                int(s.value("RubberBand/StrokeGreen", 255)),
                int(s.value("RubberBand/StrokeBlue", 255)),
                200,
            )
            self.rubber_band.setFillColor(fill)
            self.rubber_band.setStrokeColor(stroke)

        vl = self.active_layer()
        vl = vl if isinstance(vl, QgsVectorLayer) else None
        self.rubber_band.setToGeometry(f.geometry(), vl)

    def _show_plugin(self, plugin):
        plugin.set_map_canvas(self.map_canvas)
        plugin.set_layer_tree_view(self.layer_tree_view)
        plugin.show()

    def _show_information(self):
        QMessageBox.information(
            self,
            "Thông tin phần mềm",
            f"Phần mềm vGeoInt phiên bản {VERSION} (2025)\nBản quyền thuộc về Cục Tác chiến/Bộ Tổng Tham mưu",
        )

    def _show_contact(self):
        QMessageBox.information(
            self,
            "Liên hệ",
            "Nhóm tác giả:\n"
            "Phạm Xuân Hoàn, 0989.875.111, hoanpx@gmail.com\n"
            "Phạm Hữu Hoàng, 0941.688.367, phamhuuhoang99@gmail.com\n",
        )

    def _current_layer_changed(self, layer: QgsMapLayer):
        if self.tool_identify_feature is None:
            return  # window closed (map tools deleted); the project may still be cleared afterwards
        if isinstance(layer, QgsVectorLayer):
            self.tool_identify_feature.setLayer(layer)
            self.set_brightness_contrast_enabled(False)
            self.transparent_sdr.setValue(int(layer.opacity() * 100))
        elif isinstance(layer, QgsRasterLayer):
            self.set_brightness_contrast_enabled(True)
            f = layer.brightnessFilter()
            self.brightness_sdr.setValue(f.brightness())
            self.contrast_sdr.setValue(f.contrast())
            self.transparent_sdr.setValue(int(layer.renderer().opacity() * 100))

    def annotation_created(self, anno):
        # Lệnh này tự động chèn annotation vào map canvas
        QgsMapCanvasAnnotationItem(anno, self.map_canvas)

    def annotation_about_to_be_removed(self, anno):
        """Take its canvas item away too (QGIS desktop does it): otherwise "Dự án mới", deleting notes or
        reopening a project left empty items on the canvas, more at each time."""
        scene = self.map_canvas.scene()
        for item in list(scene.items()):
            if isinstance(item, QgsMapCanvasAnnotationItem) and item.annotation() is anno:
                scene.removeItem(item)  # back in Python's hands: deleted with the reference

    # ----------------------------------------------------------- vector edit
    def vector_layer_editing(self) -> QgsVectorLayer | None:
        # All project layers (the C++ only looked at visible canvas layers, so hiding the edited
        # layer made it "forget" that a layer was in edit mode).
        for layer in self.project.mapLayers().values():
            if isinstance(layer, QgsVectorLayer) and layer.isEditable():
                return layer
        return None

    def new_geometry_layer(self, geometry_type: Qgis.GeometryType) -> QgsVectorLayer | None:
        """"Thêm đối tượng điểm/đường/vùng": the "Tạo lớp mới" dialog, then (optionally) draw on the layer."""
        from vgeoint.app.dialogs.new_layer import GEOMETRIES, NewLayerDialog

        dialog = add_minimize_button(NewLayerDialog(self, geometry_type, self.project.crs(), self.project))
        if not dialog.exec() or dialog.layer is None:
            return None
        layer = dialog.layer
        self.main_controller.vector_model.add_vector_layer(layer)
        where = "lớp tạm trong bộ nhớ" if layer.providerType() == "memory" else layer.source().split("|")[0]
        self._push(f"Thêm {GEOMETRIES[geometry_type][0]}", f"Đã tạo lớp \"{layer.name()}\" ({where})",
                   Qgis.MessageLevel.Info)
        if dialog.start_drawing():
            self.start_creating(layer)
            if layer.isEditable():
                self.create_features_panel.show()
        return layer

    def add_geometry_layer(self, geometry_type: Qgis.GeometryType) -> QgsVectorLayer | None:
        """Add a new empty (temporary) layer of that geometry type ("Thêm đối tượng điểm/đường/vùng").

        Unlike the C++ app it does not start editing or a drawing tool: drawing starts from
        "Bật/tắt chỉnh sửa" -> "Tạo đối tượng" -> pick the layer (ArcGIS-like).
        """
        vn_name, wkb = {
            Qgis.GeometryType.Point: ("Điểm", "Point"),
            Qgis.GeometryType.Line: ("Đường", "LineString"),
            Qgis.GeometryType.Polygon: ("Vùng", "Polygon"),
        }[geometry_type]
        existing = {layer.name() for layer in self.project.mapLayers().values()}
        name, n = vn_name, 1
        while name in existing:
            n += 1
            name = f"{vn_name} {n}"

        layer = QgsVectorLayer(f"{wkb}?crs={self.project.crs().authid()}&index=yes", name, "memory")
        if not layer.isValid():
            self._push(f"Thêm {vn_name}", "Không tạo được lớp mới", Qgis.MessageLevel.Critical)
            return None
        self.project.addMapLayer(layer)
        self.layer_tree_view.setCurrentLayer(layer)
        self._push(
            f"Thêm {vn_name}",
            f"Đã thêm lớp \"{name}\". Để vẽ: Bật chỉnh sửa → Tạo đối tượng → chọn lớp.",
            Qgis.MessageLevel.Info,
        )
        return layer

    def get_raster_layer_argv(self) -> str:
        return "|".join(f"{lyr.name()}|{lyr.source()}" for lyr in self.raster_layers())

    # -------------------------------------------------------------- settings
    def load_settings(self):
        s = settings()
        # Layout first, then the window geometry: the other way round, a saved layout made Qt crash in show().
        for key, restore in (
            (_window_state_key(), lambda state: self.restoreState(state, WINDOW_STATE_VERSION)),
            ("Geometry", self.restoreGeometry),
            ("LayerPanelWidget/geometry", self.layer_panel_widget.restoreGeometry),
            ("OverviewWidget/geometry", self.overview_widget.restoreGeometry),
        ):
            value = s.value(key)
            if value is not None:
                restore(value)
        if s.value(_window_state_key()) is None:  # first start: give the overview a usable height
            docks = [self.layer_panel_widget, self.overview_widget]
            self.resizeDocks(docks, [DOCK_DEFAULT_WIDTH] * 2, Qt.Orientation.Horizontal)
            self.resizeDocks(docks, [500, OVERVIEW_DEFAULT_HEIGHT], Qt.Orientation.Vertical)
        self.arrange_tool_bars()

    def restore_classic_layout(self):
        """Put back the toolbars and docks saved by the last Classic session.

        Used when switching to Classic in a session started in Modern: the toolbars the user hid in Classic are
        not known otherwise, and showing them all would be saved as the Classic layout on exit.
        """
        state = settings().value(CLASSIC_STATE_KEY)
        if state is not None:
            self.restoreState(state, WINDOW_STATE_VERSION)
            self.arrange_tool_bars()

    def arrange_tool_bars(self):
        """All toolbars on one row at the top, in creation order, without gaps; empty ones hidden.

        A saved window state could leave toolbars on a second row or spread out with gaps; when the row is
        too narrow, Qt shrinks the toolbars and moves the remaining icons into their » menu instead.
        """
        for tb in [t for t in self.findChildren(QToolBar) if t.parent() is self]:
            self.removeToolBarBreak(tb)
            self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
            if not any(not a.isSeparator() for a in tb.actions()):
                tb.hide()

    def save_settings(self):
        s = settings()
        s.setValue("Geometry", self.saveGeometry())
        s.setValue(_window_state_key(), self.saveState(WINDOW_STATE_VERSION))
        s.setValue("LayerPanelWidget/geometry", self.layer_panel_widget.saveGeometry())
        s.setValue("OverviewWidget/geometry", self.overview_widget.saveGeometry())
