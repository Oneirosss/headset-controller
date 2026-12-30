"""Application entry point with single-instance IPC and KDE tray lifecycle."""

from __future__ import annotations

import signal
import sys
from pathlib import Path

from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import QApplication

from .pipewire_engine import PipeWireEngine
from .state import AppSettings
from .ui.main_window import HeadsetMainWindow

IPC_SERVER_NAME = "vini-headset-controller-ipc"


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Headset Controller")
    app.setDesktopFileName("headset-controller")
    app.setQuitOnLastWindowClosed(False)

    # Single-instance check: if already running, bring window to front!
    probe = QLocalSocket()
    probe.connectToServer(IPC_SERVER_NAME)
    if probe.waitForConnected(250):
        probe.write(b"SHOW")
        probe.flush()
        probe.waitForBytesWritten(250)
        probe.disconnectFromServer()
        return 0

    QLocalServer.removeServer(IPC_SERVER_NAME)
    server = QLocalServer()
    server.listen(IPC_SERVER_NAME)

    settings = AppSettings.load()
    engine = PipeWireEngine(settings)
    win = HeadsetMainWindow(settings, engine)

    def _on_ipc_conn() -> None:
        sock = server.nextPendingConnection()
        if sock:
            sock.waitForReadyRead(200)
            sock.readAll()
            sock.disconnectFromServer()
            win._show_and_raise()

    server.newConnection.connect(_on_ipc_conn)

    # Clean SIGINT/SIGTERM exit
    def _handle_sig(*_args) -> None:
        win._quit_app()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    start_minimized = "--minimized" in sys.argv
    if not start_minimized:
        win.show()

    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
