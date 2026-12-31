"""Signs for places on the map: a white picture on a coloured badge. Not in the C++ app.
The picture is put into the symbol itself, so a saved project shows it on any computer."""

import base64

from qgis.core import QgsMarkerSymbol, QgsSvgMarkerSymbolLayer
from qgis.PyQt.QtCore import QByteArray, Qt
from qgis.PyQt.QtGui import QIcon, QPainter, QPixmap
from qgis.PyQt.QtSvg import QSvgRenderer

LINE = 'fill="none" stroke="#ffffff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"'
# picture -> (badge is round, drawing in a box of 24 x 24)
SIGNS = {
    "plane": (True, '<path fill="#ffffff" d="M12 2C13.1 2 13.7 3.4 13.7 5V9L21.5 13.8V16L13.7 13.7V18L16 19.8V21.4L12 20.3L8 21.4V19.8'
                    'L10.3 18V13.7L2.5 16V13.8L10.3 9V5C10.3 3.4 10.9 2 12 2Z"/>'),
    "flag": (False, '<path fill="#ffffff" d="M5.5 3H7.8V21.5H5.5Z"/><path fill="#ffffff" d="M7.8 4H20L16.6 8.7L20 13.4H7.8Z"/>'),
    "question": (True, f'<path {LINE} d="M8.2 8.6A3.9 3.9 0 1 1 13.8 12C12.5 12.8 12 13.4 12 14.8"/>'
                       '<circle cx="12" cy="19.4" r="1.7" fill="#ffffff"/>'),
    "building": (False, '<path fill="#ffffff" fill-rule="evenodd" d="M5 3H19V21H13.7V17H10.3V21H5ZM8 6V8.4H10.6V6ZM13.4 6V8.4H16V6ZM8 11V13.4H10.6V11Z'
                        'M13.4 11V13.4H16V11Z"/>'),
    "heli": (True, f'<path {LINE} d="M7.8 5V19M16.2 5V19M7.8 12H16.2"/>'),
}


def svg_of(sign: str, color: str) -> bytes:
    round_, drawing = SIGNS[sign]
    corner = 14.5 if round_ else 6
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32"><rect x="1.5" y="1.5" width="29" height="29" '
            f'rx="{corner}" ry="{corner}" fill="{color}" stroke="#ffffff" stroke-width="2"/>'
            f'<g transform="translate(5.2 5.2) scale(0.9)">{drawing}</g></svg>').encode()


def symbol_of(sign: str, color: str, size: float) -> QgsMarkerSymbol:
    """size in millimetres"""
    return QgsMarkerSymbol([QgsSvgMarkerSymbolLayer("base64:" + base64.b64encode(svg_of(sign, color)).decode(), size)])


def icon_of(sign: str, color: str) -> QIcon:
    picture = QPixmap(64, 64)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    QSvgRenderer(QByteArray(svg_of(sign, color))).render(painter)
    painter.end()
    return QIcon(picture)
