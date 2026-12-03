"""Archicad/Tapir probe thread + converter check + cached status (docs/V2_API.md section 6.8). Never blocks requests."""
from __future__ import annotations
import threading

from objcreator import build as build_mod
from objcreator.archicad import ArchicadLink
from .events import EventBus, now_iso


def converter_info() -> dict:
    try:
        return {"found": True, "path": build_mod.find_converter()}
    except FileNotFoundError as e:
        return {"found": False, "path": None, "message": str(e)}


class ArchicadStatus:
    def __init__(self, bus: EventBus):
        self.bus = bus
        self._lock = threading.Lock()
        self._probing = False
        self._tapir = {"connected": False, "port": None, "tapir_version": None, "checked": None}
        self._ac: dict | None = None
        self._conv = converter_info()

    def status(self) -> dict:
        with self._lock:
            tapir, ac, conv = dict(self._tapir), self._ac, dict(self._conv)
        reason = None
        if not conv["found"]:
            reason = "Archicad 30 not installed: LP_XMLConverter not found"
        elif not tapir["connected"]:
            reason = "Archicad/Tapir not running"
        return {"tapir": tapir, "archicad": ac, "converter": conv, "can_save": bool(conv["found"]),
                "can_send": bool(tapir["connected"] and conv["found"]), "reason": reason, "probing": self._probing}

    def probe_blocking(self) -> dict:
        link = ArchicadLink()
        tapir = {"connected": False, "port": None, "tapir_version": None, "checked": now_iso()}
        ac = None
        try:
            if link.connect():
                tapir.update(connected=True, port=link.port)
                try:
                    info = link.info()
                    tapir["tapir_version"] = info.get("tapir_version")
                    ac = {k: info.get(k) for k in ("version", "buildNumber", "languageCode")}
                except Exception:                           # noqa: BLE001 - Tapir answered, product info did not
                    pass
        except Exception:                                   # noqa: BLE001
            pass
        conv = converter_info()
        with self._lock:
            self._tapir, self._ac, self._conv = tapir, ac, conv
        st = self.status()
        self.bus.publish("archicad", st)
        return st

    def probe_async(self) -> bool:
        with self._lock:
            if self._probing:
                return False
            self._probing = True

        def run():
            try:
                self.probe_blocking()
            finally:
                self._probing = False
        threading.Thread(target=run, name="oc-archicad-probe", daemon=True).start()
        return True
