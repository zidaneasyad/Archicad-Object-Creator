"""Upload folders: raw-body PUT per file, path sanitising, streamed to disk (docs/V2_API.md section 6.2)."""
from __future__ import annotations
import re
import shutil
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from objcreator.loaders import SUPPORTED
from .errors import ApiError, not_found

CHUNK = 1 << 20
_DRIVE = re.compile(r"^[A-Za-z]:")


def clean_relpath(raw: str) -> str:
    """Normalise an uploaded relative path or raise bad_path (absolute, drive, .., NUL, > 255)."""
    if not raw or "\x00" in raw:
        raise ApiError(400, "bad_path", "empty or NUL in path")
    p = raw.replace("\\", "/")
    if p.startswith("/") or _DRIVE.match(p):
        raise ApiError(400, "bad_path", "absolute path not allowed")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or any(x == ".." for x in parts) or any(len(x) > 255 for x in parts):
        raise ApiError(400, "bad_path", "bad path")
    if any(_DRIVE.match(x) or x.endswith((" ", ".")) for x in parts):
        raise ApiError(400, "bad_path", "bad path segment")
    return str(PurePosixPath(*parts))


class Uploads:
    def __init__(self, root: Path, max_bytes: int):
        self.root, self.max_bytes = root, max_bytes
        self._lock = threading.Lock()
        self._used: dict[str, float] = {}
        root.mkdir(parents=True, exist_ok=True)

    def create(self) -> str:
        uid = "up_" + uuid.uuid4().hex[:12]
        (self.root / uid).mkdir(parents=True)
        with self._lock:
            self._used[uid] = time.time()
        return uid

    def folder(self, uid: str) -> Path:
        if not re.fullmatch(r"up_[0-9a-f]{12}", uid or "") or not (self.root / uid).is_dir():
            raise not_found("upload")
        self._used[uid] = time.time()
        return self.root / uid

    def put(self, uid: str, rel: str, rfile, length: int) -> dict:
        folder = self.folder(uid)
        rel = clean_relpath(rel)
        dest = (folder / rel).resolve()
        if not dest.is_relative_to(folder.resolve()):
            raise ApiError(400, "bad_path", "escapes upload folder")
        if length > self.max_bytes:
            raise ApiError(413, "too_large", f"file larger than {self.max_bytes // 1048576} MB")
        dest.parent.mkdir(parents=True, exist_ok=True)
        left = length
        with open(dest, "wb") as f:
            while left > 0:
                b = rfile.read(min(CHUNK, left))
                if not b:
                    break
                f.write(b)
                left -= len(b)
        if left:
            dest.unlink(missing_ok=True)
            raise ApiError(400, "bad_request", "body shorter than Content-Length")
        return {"path": rel, "bytes": length}

    def listing(self, uid: str) -> dict:
        folder = self.folder(uid)
        files = [{"path": p.relative_to(folder).as_posix(), "bytes": p.stat().st_size}
                 for p in sorted(folder.rglob("*")) if p.is_file()]
        cands = sorted((f for f in files if Path(f["path"]).suffix.lower() in SUPPORTED),
                       key=lambda f: -f["bytes"])
        return {"files": files, "main_candidates": [f["path"] for f in cands]}

    def resolve_main(self, uid: str, main: str) -> Path:
        folder = self.folder(uid)
        rel = clean_relpath(main)
        p = (folder / rel).resolve()
        if not p.is_relative_to(folder.resolve()) or not p.is_file():
            raise ApiError(400, "bad_path", f"{main} not in upload")
        if p.suffix.lower() not in SUPPORTED:
            raise ApiError(415, "unsupported_file", f"unsupported file type {p.suffix!r}")
        return p

    def delete(self, uid: str):
        folder = self.folder(uid)
        shutil.rmtree(folder, ignore_errors=True)
        self._used.pop(uid, None)

    def sweep(self, max_age_s: float = 3600.0, keep: set[str] = frozenset()):
        now = time.time()
        for uid, t in list(self._used.items()):
            if now - t > max_age_s and uid not in keep:
                shutil.rmtree(self.root / uid, ignore_errors=True)
                self._used.pop(uid, None)
