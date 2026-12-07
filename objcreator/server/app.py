"""ThreadingHTTPServer, router, auth (token/cookie/Host/Origin), static files, CLI main()
(docs/V2_API.md sections 2, 3, 6, 15)."""
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import mimetypes
import os
import platform
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from objcreator import __version__, loaders
from . import API_VERSION, APP_VERSION, glb, output, osutil, plan_out, settings as S
from objcreator.archicad import ArchicadLink, TapirError
from .archicad_status import ArchicadStatus
from .errors import ApiError, not_found
from .events import EventBus, now_iso
from .jobs import JobManager, build_summary, fit_summary
from .state import State, asset_summary, new_id
from .uploads import Uploads

log = logging.getLogger("objcreator.server")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CSP = ("default-src 'self'; img-src 'self' blob: data:; connect-src 'self' blob:; script-src 'self'; "
       "style-src 'self' 'unsafe-inline'; worker-src 'self' blob:")
MAX_JSON = 16 << 20
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("image/svg+xml", ".svg")


class OCServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not sys.platform.startswith("win")
    request_queue_size = 64

    def __init__(self, port: int = 0, workdir: str | None = None, max_upload_mb: int = 2048,
                 home: Path | None = None, probe_on_start: bool = True, idle_exit_min: float = 10.0):
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.token = secrets.token_urlsafe(32)
        self.instance_id = "i_" + secrets.token_hex(6)
        self.home = home or osutil.home_dir()
        self.home.mkdir(parents=True, exist_ok=True)
        self.workdir = Path(workdir) if workdir else Path(tempfile.gettempdir()) / f"objcreator_v2_{self.instance_id}"
        self.bus = EventBus(self.instance_id)
        self.state = State(self.workdir)
        self.uploads = Uploads(self.workdir / "uploads", int(max_upload_mb) << 20)
        self.ac = ArchicadStatus(self.bus)
        self.jobs = JobManager(self.state, self.bus, self.uploads, self.ac, self.home)
        self.stopping = threading.Event()
        self.idle_exit_s = float(idle_exit_min) * 60.0
        self.started = now_iso()
        self._thread: threading.Thread | None = None
        if probe_on_start:
            self.ac.probe_async()

    def start(self):
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="oc-http", daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def open_url(self) -> str:
        return f"{self.url}?t={self.token}"

    def request_stop(self):
        self.stopping.set()

    def idle_expired(self) -> bool:
        return (self.idle_exit_s > 0 and self.bus.idle_seconds() > self.idle_exit_s and not self.jobs.has_active())

    def close(self):
        self.stopping.set()
        self.jobs.shutdown()
        try:
            self.shutdown()
        except Exception:                                    # noqa: BLE001
            pass
        self.server_close()
        self.state.cleanup()


# ---------------------------------------------------------------------- handler
_ROUTES: list = []


def route(method: str, pattern: str):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        _ROUTES.append((method, rx, fn))
        return fn
    return deco


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: OCServer
    server_version = "ObjectCreator"
    sys_version = ""

    # quiet default logging
    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ---- low-level send
    def _headers(self, status: int, ctype: str, length: int | None, extra: dict | None = None, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("X-OC-Api", API_VERSION)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", cache)
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def send_bytes(self, status: int, data: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store"):
        self._headers(status, ctype, len(data), extra, cache)
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, status: int, obj, extra: dict | None = None):
        self.send_bytes(status, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json", extra)

    def send_empty(self, status: int, extra: dict | None = None):
        self._headers(status, "text/plain", 0, extra)

    def send_cached(self, data: bytes, ctype: str, etag: str):
        etag = '"' + etag + '"'
        if self.headers.get("If-None-Match") == etag:
            self._headers(304, ctype, None, {"ETag": etag}, "private, max-age=3600")
            return
        self.send_bytes(200, data, ctype, {"ETag": etag}, "private, max-age=3600")

    # ---- auth
    def _host_ok(self) -> bool:
        h = (self.headers.get("Host") or "").lower()
        return h in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}")

    def _origin_ok(self) -> bool:
        o = self.headers.get("Origin")
        return o is None or o.lower() in (f"http://127.0.0.1:{self.server.port}", f"http://localhost:{self.server.port}")

    def _token_ok(self) -> bool:
        tok = self.server.token
        hv = self.headers.get("X-OC-Token")
        if hv and secrets.compare_digest(hv.encode(), tok.encode()):
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "oc_token" and v and secrets.compare_digest(v.encode(), tok.encode()):
                return True
        return False

    # ---- dispatch
    def _dispatch(self):
        try:
            self._handle()
        except ApiError as e:
            if e.status in (413, 411):
                self.close_connection = True
            self.send_json(e.status, e.body())
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True
        except Exception:                                      # noqa: BLE001
            log.exception("unhandled error on %s %s", self.command, self.path)
            try:
                self.send_json(500, ApiError(500, "internal", "internal server error").body())
            except Exception:                                  # noqa: BLE001
                self.close_connection = True

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _dispatch

    def _handle(self):
        u = urlsplit(self.path)
        path, q = u.path, {k: v[-1] for k, v in parse_qs(u.query).items()}
        if not self._host_ok():
            raise ApiError(421, "forbidden_host", "bad Host header")
        mutating = self.command in ("POST", "PUT", "PATCH", "DELETE")
        if mutating and not self._origin_ok():
            raise ApiError(403, "forbidden_origin", "bad Origin header")
        if path == "/favicon.ico":
            return self.send_empty(204)
        if path == "/" and "t" in q and secrets.compare_digest(q["t"].encode(), self.server.token.encode()):
            return self.send_empty(303, {"Location": "/", "Set-Cookie":
                                         f"oc_token={self.server.token}; HttpOnly; SameSite=Strict; Path=/"})
        if not self._token_ok():
            raise ApiError(401, "unauthorized", "missing or wrong token")
        method = "GET" if self.command == "HEAD" else self.command
        for m, rx, fn in _ROUTES:
            mt = rx.match(path)
            if mt and m == method:
                return fn(self, mt, q)
        if method == "GET" and not path.startswith("/api/"):
            return self._static(path)
        if any(rx.match(path) for _, rx, _ in _ROUTES):
            raise ApiError(405, "bad_request", "method not allowed")
        raise not_found("route")

    # ---- body helpers
    def _length(self) -> int:
        cl = self.headers.get("Content-Length")
        if cl is None or not cl.isdigit():
            raise ApiError(411, "bad_request", "Content-Length required")
        return int(cl)

    def read_json(self) -> dict:
        n = self._length()
        if n > MAX_JSON:
            raise ApiError(413, "too_large", "JSON body too large")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        try:
            v = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "bad_request", "invalid JSON") from None
        if not isinstance(v, dict):
            raise ApiError(400, "bad_request", "JSON object expected")
        return v

    # ---- static
    def _static(self, path: str):
        if path == "/":
            rel = "index.html"
        elif path.startswith("/static/"):
            rel = path[len("/static/"):]
        else:
            raise not_found("route")
        from urllib.parse import unquote
        rel = unquote(rel)
        f = (WEB_DIR / rel).resolve()
        if "\x00" in rel or not f.is_relative_to(WEB_DIR.resolve()) or not f.is_file():
            raise not_found("file")
        data = f.read_bytes()
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_bytes(200, data, ctype, cache="no-store")


# ---------------------------------------------------------------------- routes: meta
@route("GET", "/api/v1/version")
def r_version(h: Handler, m, q):
    import numpy
    import trimesh
    h.send_json(200, {"api": API_VERSION, "app": APP_VERSION, "instance_id": h.server.instance_id,
                      "python": platform.python_version(), "platform": sys.platform,
                      "engine": {"trimesh": trimesh.__version__, "numpy": numpy.__version__},
                      "supported": list(loaders.SUPPORTED)})


@route("GET", "/api/v1/settings/schema")
def r_schema(h, m, q):
    h.send_json(200, S.schema())


@route("POST", "/api/v1/settings/normalise")
def r_normalise(h, m, q):
    body = h.read_json()
    raw = body.get("settings") or {}
    new, changed = S.normalise(raw)
    old = body.get("previous")
    inv = S.invalidates(S.normalise(old)[0], new) if isinstance(old, dict) else []
    h.send_json(200, {"settings": new, "changed": changed, "invalidates": inv})


@route("GET", "/api/v1/prefs")
def r_prefs(h, m, q):
    h.send_json(200, osutil.load_prefs(h.server.home))


@route("PUT", "/api/v1/prefs")
def r_prefs_put(h, m, q):
    h.send_json(200, osutil.save_prefs(h.server.home, h.read_json()))


@route("POST", "/api/v1/shutdown")
def r_shutdown(h, m, q):
    h.read_json()
    h.send_json(202, {"stopping": True})
    h.server.request_stop()


# ---------------------------------------------------------------------- routes: uploads
@route("POST", "/api/v1/uploads")
def r_up_new(h, m, q):
    h.read_json()
    h.send_json(201, {"upload_id": h.server.uploads.create()})


@route("PUT", r"/api/v1/uploads/(up_[0-9a-f]+)/files/(.+)")
def r_up_put(h, m, q):
    from urllib.parse import unquote
    n = h._length()
    try:
        info = h.server.uploads.put(m.group(1), unquote(m.group(2)), h.rfile, n)
    except ApiError:
        h.close_connection = True                              # body may be unread: do not reuse the socket
        raise
    h.send_json(201, info)


@route("GET", r"/api/v1/uploads/(up_[0-9a-f]+)")
def r_up_get(h, m, q):
    h.send_json(200, h.server.uploads.listing(m.group(1)))


@route("DELETE", r"/api/v1/uploads/(up_[0-9a-f]+)")
def r_up_del(h, m, q):
    h.server.uploads.delete(m.group(1))
    h.send_empty(204)


# ---------------------------------------------------------------------- routes: jobs
@route("POST", "/api/v1/jobs")
def r_job_new(h, m, q):
    h.send_json(202, h.server.jobs.submit(h.read_json()))


@route("GET", "/api/v1/jobs")
def r_job_list(h, m, q):
    h.send_json(200, {"jobs": h.server.jobs.list(active=q.get("active") == "1")})


@route("GET", r"/api/v1/jobs/(job_[0-9a-f]+)")
def r_job_get(h, m, q):
    h.send_json(200, h.server.jobs.get(m.group(1)).public())


@route("POST", r"/api/v1/jobs/(job_[0-9a-f]+)/cancel")
def r_job_cancel(h, m, q):
    h.read_json()
    j = h.server.jobs.get(m.group(1))
    was_finished = j.finished
    j = h.server.jobs.cancel(m.group(1))
    h.send_json(200 if was_finished else 202, j.public())


# ---------------------------------------------------------------------- routes: assets
@route("GET", r"/api/v1/assets/(as_[0-9a-f]+)")
def r_asset(h, m, q):
    h.send_json(200, asset_summary(h.server.state.asset(m.group(1))))


@route("GET", r"/api/v1/assets/(as_[0-9a-f]+)/original\.glb")
def r_asset_glb(h, m, q):
    rec = h.server.state.asset(m.group(1))
    per_part = q.get("per_part") == "1"
    key = ("orig", per_part, rec.materials_rev)
    with rec.cache_lock:
        data = rec.glb_cache.get(key)
        if data is None:
            data = glb.asset_glb(rec, per_part=per_part)
            rec.glb_cache.clear()
            rec.glb_cache[key] = data
    h.send_cached(data, "model/gltf-binary", f"{rec.asset_id}-o{int(per_part)}-r{rec.materials_rev}")


@route("GET", r"/api/v1/assets/(as_[0-9a-f]+)/lean")
def r_asset_lean(h, m, q):
    rec = h.server.state.asset(m.group(1))
    if rec.lean_report is None:
        raise not_found("lean report")
    h.send_json(200, rec.lean_report)


@route("GET", r"/api/v1/assets/(as_[0-9a-f]+)/textures/(m\d+)")
def r_asset_tex(h, m, q):
    rec = h.server.state.asset(m.group(1))
    spec = rec.asset.materials[rec.resolve_mid(m.group(2))]
    if not spec.texture or not Path(spec.texture.path).is_file():
        raise not_found("texture")
    p = Path(spec.texture.path)
    h.send_bytes(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                 cache="private, max-age=3600")


@route("PATCH", r"/api/v1/assets/(as_[0-9a-f]+)/materials/(m\d+)")
def r_material(h, m, q):
    body = h.read_json()
    st, rec = h.server.state, h.server.state.asset(m.group(1))
    applied = st.edit_material(rec, m.group(2), body.get("color"), body.get("transparency"))
    if applied:
        h.server.bus.publish("asset", {"asset_id": rec.asset_id, "materials_rev": rec.materials_rev})
        h.send_json(200, {"applied": "now", "materials_rev": rec.materials_rev})
    else:
        h.send_json(202, {"applied": "after_job", "materials_rev": rec.materials_rev})


@route("DELETE", r"/api/v1/assets/(as_[0-9a-f]+)")
def r_asset_del(h, m, q):
    h.server.state.delete_asset(m.group(1))
    h.send_empty(204)


# ---------------------------------------------------------------------- routes: fits / plans / builds
@route("GET", r"/api/v1/fits/(fit_[0-9a-f]+)")
def r_fit(h, m, q):
    st = h.server.state
    fr = st.fit(m.group(1))
    h.send_json(200, fit_summary(st.asset(fr.asset_id), fr))


@route("GET", r"/api/v1/fits/(fit_[0-9a-f]+)/lod/([123])\.glb")
def r_fit_glb(h, m, q):
    st = h.server.state
    fr = st.fit(m.group(1))
    rec = st.asset(fr.asset_id)
    n = int(m.group(2))
    if fr.mode == "asis" and n != 1:
        raise not_found("level")
    from objcreator import loaders
    preview_working = fr.mode == "asis" and loaders.is_reduced(rec.asset)    # full-res scan: preview the reduced copy
    dev, heat = q.get("deviation", "1") != "0", q.get("heat") == "1"
    per_part = q.get("per_part") == "1"
    summ = fit_summary(rec, fr)["levels"][str(n)]
    key = (n, dev, heat, per_part, rec.materials_rev)
    with rec.cache_lock:
        data = fr.glb_cache.get(key)
        if data is None:
            data = glb.asset_glb(rec, per_part=per_part) if preview_working else \
                glb.fits_glb(rec, fr, n, deviation=dev, heat=heat, heat_max_mm=summ["heat_max_mm"], per_part=per_part)
            fr.glb_cache[key] = data
    h.send_cached(data, "model/gltf-binary", f"{fr.fit_id}-{n}-{int(dev)}{int(heat)}{int(per_part)}-r{rec.materials_rev}")


@route("GET", r"/api/v1/plans/(pl_[0-9a-f]+)")
def r_plan(h, m, q):
    st = h.server.state
    pr = st.plan(m.group(1))
    h.send_json(200, plan_out.plan_summary(pr.plan, pr.plan_id, pr.asset_id))


@route("GET", r"/api/v1/plans/(pl_[0-9a-f]+)\.json")
def r_plan_json(h, m, q):
    pr = h.server.state.plan(m.group(1))
    data = pr.cache.get("json")
    if data is None:
        data = pr.cache["json"] = json.dumps(plan_out.plan_json(pr.plan, pr.plan_id, pr.height_m),
                                             separators=(",", ":")).encode("utf-8")
    h.send_cached(data, "application/json", pr.plan_id + "-j")


@route("GET", r"/api/v1/plans/(pl_[0-9a-f]+)\.svg")
def r_plan_svg(h, m, q):
    pr = h.server.state.plan(m.group(1))
    data = pr.cache.get("svg")
    if data is None:
        data = pr.cache["svg"] = plan_out.plan_svg(pr.plan, pr.height_m).encode("utf-8")
    h.send_cached(data, "image/svg+xml", pr.plan_id + "-s")


@route("GET", r"/api/v1/builds/(bd_[0-9a-f]+)")
def r_build(h, m, q):
    st = h.server.state
    br = st.build(m.group(1))
    h.send_json(200, build_summary(br, st.assets.get(br.asset_id)))


@route("GET", r"/api/v1/builds/(bd_[0-9a-f]+)/download\.zip")
def r_build_zip(h, m, q):
    br = h.server.state.build(m.group(1))
    tmp, size = output.zip_to_tempfile(br, include_xml=q.get("xml") == "1")
    try:
        name = quote(br.name + ".zip")
        h._headers(200, "application/zip", size, {"Content-Disposition": f'attachment; filename="{br.name}.zip"; '
                                                   f"filename*=UTF-8''{name}"})
        if h.command != "HEAD":
            shutil.copyfileobj(tmp, h.wfile, 1 << 20)
    finally:
        tmp.close()


@route("GET", r"/api/v1/builds/(bd_[0-9a-f]+)/files/(.+)")
def r_build_file(h, m, q):
    from urllib.parse import unquote
    br = h.server.state.build(m.group(1))
    name = unquote(m.group(2))
    cands = {p.name: p for p in output.build_files(br, include_xml=True)}
    if name not in cands:
        raise not_found("file")
    p = cands[name]
    h.send_bytes(200, p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream")


# ---------------------------------------------------------------------- routes: archicad, os
@route("GET", "/api/v1/archicad")
def r_ac(h, m, q):
    h.send_json(200, h.server.ac.status())


@route("POST", "/api/v1/archicad/probe")
def r_ac_probe(h, m, q):
    h.read_json()
    h.server.ac.probe_async()
    h.send_json(202, h.server.ac.status())


@route("GET", "/api/v1/archicad/surfaces")
def r_ac_surf(h, m, q):
    h.send_json(200, {"surfaces": [], "reserved": True})       # reserved (spec gap G3)


@route("GET", "/api/v1/archicad/names")
def r_ac_names(h, m, q):
    name = (q.get("name") or "").strip()
    if not name:
        raise ApiError(400, "bad_request", "name is required")
    link = ArchicadLink()
    if not link.connect():
        raise ApiError(409, "archicad_not_connected", "Archicad/Tapir not running")
    try:
        h.send_json(200, link.name_info(name))
    except TapirError as e:
        raise ApiError(502, "archicad_error", str(e)) from None


@route("POST", "/api/v1/os/pick-folder")
def r_pick(h, m, q):
    body = h.read_json()
    f = osutil.pick_folder(body.get("start"))
    if f is None:
        return h.send_empty(204)
    h.send_json(200, {"folder": f})


@route("POST", "/api/v1/os/reveal")
def r_reveal(h, m, q):
    body = h.read_json()
    if body.get("build_id"):
        target = str(h.server.state.build(body["build_id"]).out_dir)
    elif isinstance(body.get("path"), str):
        target = body["path"]
    else:
        raise ApiError(400, "bad_request", "build_id or path required")
    osutil.reveal(target)
    h.send_empty(204)


# ---------------------------------------------------------------------- SSE
@route("GET", "/api/v1/events")
def r_events(h, m, q):
    last = h.headers.get("Last-Event-ID") or q.get("lastEventId")
    last_id = int(last) if last and last.isdigit() else None
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("Connection", "close")
    h.send_header("X-OC-Api", API_VERSION)
    h.end_headers()
    h.close_connection = True
    h.server.bus.stream(h.wfile, last_id, h.server.stopping)


# ---------------------------------------------------------------------- CLI
def _setup_logging(home: Path):
    root = logging.getLogger("objcreator")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    try:
        fh = logging.FileHandler(home / "server.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    except OSError:
        root.addHandler(logging.NullHandler())


def _try_existing(home: Path, file: str | None, no_browser: bool) -> bool:
    """Single instance (section 2.2): reuse a live server. -> True when handled."""
    info = osutil.read_instance(home)
    if not info:
        return False
    base = f"http://127.0.0.1:{info.get('port')}"
    hdr = {"X-OC-Token": str(info.get("token", ""))}
    try:
        req = urllib.request.Request(base + "/api/v1/version", headers=hdr)
        with urllib.request.urlopen(req, timeout=1.5) as r:
            if r.status != 200:
                return False
        if file:
            body = json.dumps({"kind": "load", "source": {"path": str(Path(file).resolve())}, "settings": {},
                               "follow": ["fit", "plan"]}).encode()
            req = urllib.request.Request(base + "/api/v1/jobs", data=body, method="POST",
                                         headers={**hdr, "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
    except Exception:                                          # noqa: BLE001 - stale file: start fresh
        return False
    if not no_browser:
        webbrowser.open(f"{base}/?t={info['token']}")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m objcreator", description="Object Creator v2 (local web app)")
    ap.add_argument("file", nargs="?", help="3D file to open on arrival")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--workdir")
    ap.add_argument("--max-upload-mb", type=int, default=2048)
    ap.add_argument("--idle-exit-min", type=float, default=10.0)
    a = ap.parse_args(argv)
    home = osutil.home_dir()
    _setup_logging(home)
    if a.file and not Path(a.file).is_file():
        print(f"file not found: {a.file}", file=sys.stderr)
        return 2
    if _try_existing(home, a.file, a.no_browser):
        return 0
    srv = OCServer(port=a.port, workdir=a.workdir, max_upload_mb=a.max_upload_mb, home=home,
                   idle_exit_min=a.idle_exit_min)
    osutil.write_instance(home, {"pid": os.getpid(), "port": srv.port, "token": srv.token,
                                 "instance_id": srv.instance_id, "started": srv.started})
    srv.start()
    if a.file:
        srv.jobs.submit({"kind": "load", "source": {"path": str(Path(a.file).resolve())}, "settings": {},
                         "follow": ["fit", "plan"]})
    print(f"Object Creator {__version__} listening on {srv.url} (Ctrl+C to stop)", flush=True)
    if not a.no_browser:
        webbrowser.open(srv.open_url())
    else:
        print(f"open: {srv.open_url()}", flush=True)
    try:
        while not srv.stopping.wait(2.0):
            if srv.idle_expired():
                log.info("idle exit")
                break
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()
        osutil.remove_instance(home, os.getpid())
    return 0
