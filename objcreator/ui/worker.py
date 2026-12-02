"""Background job runner: one QThread per job, progress via signals, cooperative cancel."""
from __future__ import annotations
import threading
import traceback

from PySide6.QtCore import QThread, Signal

from objcreator.simplify import Cancelled


class CancelFlag(threading.Event):
    """Event that is also callable: simplify.py calls .is_set(), plan2d.py calls cancel()."""

    def __call__(self) -> bool:
        return self.is_set()


class Worker(QThread):
    progress = Signal(float, str)
    result = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, kind: str, fn, parent=None):
        """fn(progress, cancel_event) -> result. progress(frac, msg) is thread-safe (Qt signal)."""
        super().__init__(parent)
        self.kind = kind
        self._fn = fn
        self.cancel_event = CancelFlag()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            res = self._fn(lambda f, m="": self.progress.emit(float(f), str(m)), self.cancel_event)
        except Cancelled:
            self.cancelled.emit()
            return
        except Exception as e:  # noqa: BLE001 - surfaced to the UI
            traceback.print_exc()
            self.failed.emit(f"{type(e).__name__}: {e}")
            return
        if self.cancel_event.is_set():
            self.cancelled.emit()
        else:
            self.result.emit(res)


class ConnectWorker(QThread):
    """Probe Tapir without blocking the UI."""
    done = Signal(bool)

    def __init__(self, link, parent=None):
        super().__init__(parent)
        self.link = link

    def run(self):
        try:
            self.done.emit(bool(self.link.connect()))
        except Exception:  # noqa: BLE001
            self.done.emit(False)
