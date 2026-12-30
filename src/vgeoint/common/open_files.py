"""Files handed from one app to another: vGeoCatalog asks the running vGeoInt to open an image. Not in the C++ app.

vGeoInt listens on a local socket (a named pipe) only the user can reach; the sender writes one line, a JSON list of paths.
"""

import getpass
import json
import logging
import os
import subprocess
import sys

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtNetwork import QLocalServer, QLocalSocket

from vgeoint.common import utils
from vgeoint.common.paths import ROOT

log = logging.getLogger(__name__)
LONGEST = 1_000_000  # bytes of a message


def server_name() -> str:
    return "-".join((*utils.SETTINGS_SCOPE, "open", getpass.getuser()))


class OpenFilesServer(QObject):
    received = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._connected)

    def listen(self) -> bool:
        """The first vGeoInt gets the files: Windows would let several listen on one name, and pick any of them."""
        probe = QLocalSocket()
        probe.connectToServer(server_name())
        if probe.waitForConnected(200):
            return False
        if not self.server.listen(server_name()):
            log.warning("Cannot listen for files: %s", self.server.errorString())
        return self.server.isListening()

    def _connected(self, *_):
        while (socket := self.server.nextPendingConnection()) is not None:
            socket.buffer = b""
            socket.readyRead.connect(lambda *_, s=socket: self._read(s))
            socket.disconnected.connect(socket.deleteLater)
            self._read(socket)  # what came before the signal was connected

    def _read(self, socket):
        socket.buffer += bytes(socket.readAll())
        line, end, _rest = socket.buffer.partition(b"\n")
        if len(socket.buffer) > LONGEST:
            socket.abort()
        elif end:
            socket.buffer = b""
            try:
                files = json.loads(line)
            except ValueError:
                files = None
            if isinstance(files, list) and files and all(isinstance(f, str) for f in files):
                self.received.emit(files)
            else:
                log.warning("Not a list of files: %r", line[:200])


def send_files(files: list[str]) -> bool:
    """False when no vGeoInt is running."""
    socket = QLocalSocket()
    socket.connectToServer(server_name())
    if not socket.waitForConnected(500):
        return False
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # only the window in front may let another one come forward
    socket.write(json.dumps(files).encode() + b"\n")
    sent = socket.waitForBytesWritten(2000)
    socket.disconnectFromServer()
    return sent


def launch(module: str, *args: str) -> subprocess.Popen:
    """Start an app of ours detached, like QProcess::startDetached."""
    source = str(ROOT / "src")  # an installed copy is not in the site-packages of its Python
    paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p != source]
    return subprocess.Popen([sys.executable, "-m", module, *args],
                            env={**os.environ, "PYTHONPATH": os.pathsep.join([source, *paths])},
                            creationflags=subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0)
