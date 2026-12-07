"""Archicad link via Tapir JSON API (HTTP POST, stdlib only). Units: metres."""
from __future__ import annotations
import json
import os
import re
import shutil
import tempfile
import time
import threading
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .model import BuildResult

PORT_RANGE = range(19723, 19744)
HOST = "127.0.0.1"
TARGET_FOLDER = "ObjectCreator"
NAMESPACE = "TapirCommand"


class TapirError(RuntimeError):
    pass


_JUNK = re.compile(r"(?i)(?<![A-Za-z0-9])(?:final|copy|new|v\d+)(?![A-Za-z0-9])|\(\d+\)")


def sanitize_name(text: str) -> str:
    """File name -> safe library part name: drop extension, junk tokens (final, copy, new, vN, (N)),
    non [A-Za-z0-9_-] runs -> '_', trim '_', max 60 chars, fallback 'Object'."""
    t = str(text).strip()
    if Path(t).suffix:
        t = Path(t).stem
    t = _JUNK.sub(" ", t)
    t = re.sub(r"[^A-Za-z0-9_-]+", "_", t)
    t = re.sub(r"_+", "_", t).strip("_")[:60].strip("_")
    return t or "Object"


def next_version_name(title: str, existing_names) -> str:
    """Return 'Title_vN' (no extension), N = max existing version + 1 (start v1).
    existing_names may carry extensions and any case; textures like Title_v2_diff.jpg count."""
    safe = re.sub(r"[^\w\-]+", "_", title.strip()).strip("_") or "Object"
    pat = re.compile(r"^" + re.escape(safe) + r"_v(\d+)(?:[._].*)?$", re.IGNORECASE)
    best = 0
    for n in existing_names:
        m = pat.match(Path(str(n)).name)
        if m:
            best = max(best, int(m.group(1)))
    return f"{safe}_v{best + 1}"


# One full library listing of a big project (7000+ parts) is slow: share it between the name check and Send.
_LIB_CACHE: dict = {}          # port -> (time, GetAvailableLibraryParts response)
LIB_CACHE_TTL = 120.0


def _names(resp: Any) -> list[str]:
    """Collect 'name' strings from any list of dicts inside a Tapir response."""
    out: list[str] = []
    if isinstance(resp, dict):
        for v in resp.values():
            if isinstance(v, list):
                for it in v:
                    if isinstance(it, dict):
                        n = it.get("name") or it.get("fileName")
                        if isinstance(n, str):
                            out.append(n)
                        else:
                            out += _names(it)
                    elif isinstance(it, str):
                        out.append(it)
            elif isinstance(v, dict):
                out += _names(v)
    return out


class ArchicadLink:
    def __init__(self, port: Optional[int] = None, timeout: float = 30.0, scan_timeout: float = 0.4,
                 host: str = HOST):
        if port is None and os.environ.get("OC_AC_PORT", "").isdigit():
            port = int(os.environ["OC_AC_PORT"])   # set by the Tapir launcher: try that Archicad first
        self.port = port
        self.timeout = timeout
        self.scan_timeout = scan_timeout
        self.host = host

    # ---- transport
    def _post(self, port: int, command: str, params: Optional[dict], timeout: float) -> dict:
        body = {"command": "API.ExecuteAddOnCommand", "parameters": {
            "addOnCommandId": {"commandNamespace": NAMESPACE, "commandName": command},
            "addOnCommandParameters": params or {}}}
        req = urllib.request.Request(f"http://{self.host}:{port}", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        if not data.get("succeeded", False):
            raise TapirError(f"{command}: {data.get('error') or data}")
        resp = (data.get("result") or {}).get("addOnCommandResponse", {})
        if isinstance(resp, dict) and "error" in resp:
            raise TapirError(f"{command}: {resp['error']}")
        return resp

    def call(self, command: str, params: Optional[dict] = None) -> dict:
        if self.port is None and not self.connect():
            raise TapirError("no Archicad/Tapir found on ports 19723-19743")
        return self._post(self.port, command, params, self.timeout)

    # ---- API
    def connect(self) -> bool:
        """Scan 19723-19743 (current port first) for a Tapir answering GetProductInfo."""
        ports = ([self.port] if self.port else []) + [p for p in PORT_RANGE if p != self.port]
        for p in ports:
            try:
                # GetAddOnVersion proves both Archicad AND the Tapir add-on answer on this port.
                # (GetProductInfo is a built-in API.* command, not a TapirCommand -> always failed.)
                self._post(p, "GetAddOnVersion", None, self.scan_timeout)
                self.port = p
                return True
            except Exception:
                continue
        self.port = None
        return False

    def info(self) -> dict:
        if self.port is None and not self.connect():
            raise TapirError("no Archicad/Tapir found on ports 19723-19743")
        body = json.dumps({"command": "API.GetProductInfo"}).encode("utf-8")
        req = urllib.request.Request(f"http://{self.host}:{self.port}", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return {"port": self.port, **(data.get("result") or {}),
                "tapir_version": self.call("GetAddOnVersion").get("version")}

    def list_surfaces(self) -> list[str]:
        r = self.call("GetAttributesByType", {"attributeType": "Surface"})
        return sorted(set(_names(r)), key=str.lower)

    def _library(self, fresh: bool = False) -> dict:
        """GetAvailableLibraryParts, cached per port for LIB_CACHE_TTL s (fresh=True forces a new listing)."""
        if self.port is None and not self.connect():
            raise TapirError("no Archicad/Tapir found on ports 19723-19743")
        hit = _LIB_CACHE.get(self.port)
        if hit and not fresh and time.monotonic() - hit[0] < LIB_CACHE_TTL:
            return hit[1]
        r = self.call("GetAvailableLibraryParts", {})
        _LIB_CACHE[self.port] = (time.monotonic(), r)
        return r

    def list_library_parts(self, type_id: Optional[str] = None, fresh: bool = False) -> list[str]:
        if type_id:
            return _names(self.call("GetAvailableLibraryParts", {"filterByTypeId": type_id}))
        return _names(self._library(fresh))

    def _stems(self, fresh: bool = False) -> list[str]:
        return [Path(n).stem if n.lower().endswith(".gsm") else n for n in self.list_library_parts(fresh=fresh)]

    def name_info(self, name: str) -> dict:
        """-> {exists, suggestion}: is `name` already a library part of the open project, and the
        next free 'Name_vN' (base name without a trailing _vN)."""
        existing = self._stems(fresh=True)            # the user's decision rests on this: always current
        exists = any(name.lower() == e.lower() for e in existing)
        m = re.match(r"^(.*?)_v\d+$", name)
        return {"name": name, "exists": exists,
                "suggestion": next_version_name(m.group(1) if m else name, existing + [m.group(0) if m else name + "_v1"])}

    def _guid_of(self, stem: str, fresh: bool = False) -> Optional[str]:
        r = self._library(fresh)
        for p in r.get("libraryParts", []):
            if str(p.get("fileName", "")).lower() == stem.lower() + ".gsm":
                return p.get("guid")
        return None

    def embed(self, result: BuildResult, name: Optional[str] = None, overwrite: bool = False) -> dict:
        """Copy gsm (+textures, renamed to TextureRef.name) into embedded folder ObjectCreator.
        `name` = explicit library part name (default: gsm file stem). overwrite=False: never overwrites, name
        bumped if taken. overwrite=True: replace the existing part (CopyFilesIntoEmbeddedLibrary
        overwriteIfExists, then ReloadLibraries; the replaced part gets a new MainGUID, checked -> 'replaced').
        Truth = library listing afterwards."""
        gsm = Path(result.gsm_path)
        if not gsm.is_file():
            raise TapirError(f"gsm not found: {gsm}")
        stem = name or gsm.stem
        existing = self._stems()
        taken = any(stem.lower() == e.lower() for e in existing)
        old_guid = self._guid_of(stem) if (taken and overwrite) else None
        if taken and not overwrite:
            m = re.match(r"^(.*?)_v\d+$", stem)
            stem = next_version_name(m.group(1) if m else stem, existing + [stem])
        gsm_name = stem + ".gsm"
        err = None
        with tempfile.TemporaryDirectory(prefix="objcreator_") as td:
            tdp = Path(td)
            shutil.copy2(gsm, tdp / gsm_name)
            files = [{"path": str(tdp / gsm_name)}]
            for t in result.textures:
                src = Path(t.path)
                # t.name may arrive as a full path (build writes the processed texture next to the gsm);
                # only the file name is the library name -> always copy INTO the temp dir.
                dst = tdp / Path(t.name or src.name).name
                if src.is_file() and dst.name not in {Path(f["path"]).name for f in files}:
                    shutil.copy2(src, dst)
                    files.append({"path": str(dst)})
            try:
                self.call("CopyFilesIntoEmbeddedLibrary",
                          {"files": files, "targetFolder": TARGET_FOLDER,
                           "overwriteIfExists": bool(overwrite and taken)})
            except Exception as e:  # error reports unreliable: verify by listing
                err = str(e)
        _LIB_CACHE.pop(self.port, None)
        files_out = [Path(f["path"]).name for f in files]
        if err is None and not (overwrite and taken):
            # New name and a clean copy: don't block on the reload (minutes on big projects). Archicad
            # finishes it in the background; the part shows in the library when the reload is done.
            port = self.port
            threading.Thread(target=self._reload_quietly, args=(port,), daemon=True).start()
            return {"ok": True, "name": stem, "gsm_name": gsm_name, "folder": TARGET_FOLDER, "files": files_out,
                    "reported_error": None, "verified": False,
                    "note": "Copied; Archicad is reloading its libraries (the part appears when that finishes)."}
        try:                                           # overwrite / reported error: wait and verify
            self._post(self.port, "ReloadLibraries", None, 180.0)
        except Exception:
            pass
        ok = stem.lower() in [s.lower() for s in self._stems(fresh=True)]
        out = {"ok": ok, "name": stem, "gsm_name": gsm_name, "folder": TARGET_FOLDER,
               "files": files_out, "reported_error": err, "verified": True}
        if overwrite and taken:
            new_guid = self._guid_of(stem) if ok else None     # listing just refreshed above
            out["replaced"] = bool(old_guid and new_guid and old_guid != new_guid)
            out["ok"] = ok and out["replaced"]
            if ok and not out["replaced"] and not err:
                out["reported_error"] = "Archicad kept the old part (library part GUID unchanged after overwrite)."
        return out

    def _reload_quietly(self, port: int) -> None:
        try:
            self._post(port, "ReloadLibraries", None, 600.0)
        except Exception:
            pass
        finally:
            _LIB_CACHE.pop(port, None)

    def place(self, gsm_name: str, x: float = 0.0, y: float = 0.0, z: float = 0.0,
              parameters: Optional[dict] = None) -> dict:
        """Create one Object from a loaded library part (name with or without .gsm)."""
        name = Path(gsm_name).stem if gsm_name.lower().endswith(".gsm") else gsm_name
        obj: dict = {"libraryPartName": name, "coordinates": {"x": x, "y": y, "z": z}}
        if parameters:
            obj["parameters"] = [{"name": k, "value": v} for k, v in parameters.items()]
        return self.call("CreateObjects", {"objectsData": [obj]})
