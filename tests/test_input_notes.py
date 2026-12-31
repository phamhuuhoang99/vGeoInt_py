"""The (i) "Dữ liệu đầu vào" button next to the input of the processing dialogs."""

import importlib
import os

import pytest
from qgis.PyQt.QtWidgets import QToolButton

from vgeoint.app.dialogs._input_notes import BUTTON_OBJECT_NAME, INPUT_NOTES, add_input_note

MODULES = {
    "ColorCompositeDialog": "color_composite", "BandMathDialog": "band_math",
    "BrightnessContrastDialog": "brightness_contrast", "ImageFilterDialog": "image_filter",
    "ImageSplitDialog": "image_split", "ImageConcatenatingDialog": "image_concatenating",
    "ColorSpaceConvertionDialog": "color_space_convertion", "ImageEnhancementDialog": "raster_analysis",
    "PcaDialog": "raster_analysis", "ChangeDetectionDialog": "change_detection",
    "MotionDetectionDialog": "motion_detection", "ObjectTrackingDialog": "object_tracking",
    "ShipDetectionDialog": "ship_detection", "ShipTrackingDialog": "ship_tracking",
    "VehicleTrackingDialog": "vehicle_tracking", "BuildingSegmentationDialog": "building_segmentation",
    "WaterExtractionDialog": "water_extraction",
    "TankDetectionDialog": "tank_detection", "ImageBlendingDialog": "image_blending",
    "MetadataViewerDialog": "metadata_viewer", "AutoClassificationDialog": "auto_classification",
    "GoogleEarthEngineDialog": "google_earth_engine", "FreeImageryDialog": "free_imagery",
    "UavTrajectoryDialog": "uav_trajectory", "SatelliteTrajectoryDialog": "satellite_trajectory",
    "TankObjectDialog": "object_detection", "AircraftObjectDialog": "object_detection",
    "IntelReportDialog": "intel_report", "SeaMonitorDialog": "sea_monitor",
    "ConstructionMonitorDialog": "construction_monitor", "WatchesDialog": "watches",
    "RegionReportDialog": "region_report", "YearlyImagesDialog": "yearly_images",
    "FireMonitorDialog": "fire_monitor", "FloodMonitorDialog": "flood_monitor", "TerrainDialog": "terrain",
    "AlertZonesDialog": "alert_zones",
    "CoordinatesDialog": "coordinates",
    "PostsDialog": "posts",
    "RouteDialog": "route", "LandingDialog": "landing", "AccuracyDialog": "accuracy", "TargetBookDialog": "target_book", "BasesDialog": "bases",
    "UnitListDialog": "unit_list", "InfrastructureDialog": "infrastructure", "ImpactDialog": "impact",
    "OfflineDialog": "offline", "CriticalDialog": "critical", "SimilarDialog": "similar", "GroundChangeDialog": "ground_change",
}


def _make(window, name):
    cls = getattr(importlib.import_module(f"vgeoint.app.dialogs.{MODULES[name]}"), name)
    if name == "ImageBlendingDialog":
        return cls(window)
    return cls(window, window.map_canvas, window.layer_tree_view)


def test_every_note_has_a_dialog():
    assert set(INPUT_NOTES) == set(MODULES)


@pytest.mark.parametrize("name", sorted(MODULES))
def test_info_button(window, qtbot, name):
    from vgeoint.app.dialogs._input_notes import NotePopup, find_input

    dlg = _make(window, name)
    anchor = find_input(dlg)
    button = add_input_note(dlg)
    assert button is not None and button.objectName() == BUTTON_OBJECT_NAME
    assert add_input_note(dlg) is None  # once only
    dlg.show()
    qtbot.wait(30)
    assert button.isVisible()
    if anchor is not None:
        # right after the input, on the same row
        a, b = anchor.geometry(), button.geometry()
        a_top = anchor.mapTo(dlg, anchor.rect().topLeft())
        b_top = button.mapTo(dlg, button.rect().topLeft())
        assert b_top.x() >= a_top.x() + a.width() - 2 and b_top.x() - (a_top.x() + a.width()) < 200 and abs((b_top.y() + b.height() / 2) - (a_top.y() + a.height() / 2)) < 12
    assert not dlg.findChildren(NotePopup)
    button.click()
    popups = dlg.findChildren(NotePopup)
    assert len(popups) == 1 and popups[0].isVisible()
    assert "Dữ liệu đầu vào" in popups[0].label.text()
    out = os.environ.get("VGEOINT_NOTE_SHOTS")
    if out:
        dlg.grab().save(os.path.join(out, f"{name}.png"))
        popups[0].grab().save(os.path.join(out, f"{name}_popup.png"))
        print(f"\nANCHOR {name}: {anchor.objectName() if anchor else None} {type(anchor).__name__}")
    popups[0].close()
    dlg.close()


def test_controller_adds_note(window, monkeypatch):
    from qgis.PyQt.QtWidgets import QDialog

    monkeypatch.setattr(QDialog, "exec", lambda self: 0)
    dialog = window.main_controller._exec_dialog(
        "image_concatenating", "ImageConcatenatingDialog", window, window.map_canvas, window.layer_tree_view)
    assert dialog.findChild(QToolButton, BUTTON_OBJECT_NAME) is not None
