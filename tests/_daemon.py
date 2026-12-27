"""Servers with a fake service, shared by the daemon tests."""

import threading
import time
from unittest.mock import MagicMock

from furokuya.ipc_service import IPCServer, FurokuyaClient, FurokuyaService


def wait_for(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()


def quiet_service():
    service = MagicMock(spec=FurokuyaService)
    service.get_status.side_effect = lambda: {"status": "running"}
    service.scan_games.return_value = {}
    return service


class BlockingService:
    """``service.apply_patch`` says ``entered`` and works until ``release`` is set."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.service = quiet_service()
        self.service.apply_patch.side_effect = self._apply

    def _apply(self, app_id, log_callback=None):
        self.calls.append(app_id)
        self.entered.set()
        self.release.wait(20)
        return {"success": True}


def make_server(tmp_path, service=None, name="d.sock"):
    path = tmp_path / name
    return IPCServer(service=service or quiet_service(), socket_path=path), FurokuyaClient(socket_path=path)
