"""--selftest [file]: load a 3D file (default: a procedural chair generated on the fly, no asset files needed),
fit, bake plan, build into a temp dir, then drive the local HTTP server end to end. Exit 0 = OK."""
from __future__ import annotations
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

def _log_path() -> Path:
    d = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    return d / "selftest.log"


def _server_smoke(path: Path, out: str, have_conv: bool, say):
    """Start the v2 server on a free port and drive it over HTTP: auth, upload, load+fit+plan, GLB, SVG, SSE hello,
    build + zip when the converter exists."""
    import http.client
    import json
    from objcreator.server.app import OCServer

    srv = OCServer(port=0, workdir=str(Path(out) / "srv"), home=Path(out) / "home", probe_on_start=False,
                   idle_exit_min=0)
    srv.start()
    hdr = {"X-OC-Token": srv.token}

    def call(method, url, body=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=300)
        h = dict(hdr)
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, url, body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        c.close()
        return r.status, r.getheader("Content-Type", ""), payload

    def jcall(method, url, body=None):
        st, _, pl = call(method, url, body)
        return st, (json.loads(pl) if pl else None)

    def wait_idle(limit=300.0):
        t0 = time.time()
        while time.time() - t0 < limit:
            st, d = jcall("GET", "/api/v1/jobs?active=1")
            if not d["jobs"]:
                return
            time.sleep(0.25)
        raise AssertionError("jobs did not finish")

    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        c.request("GET", "/api/v1/version")
        r = c.getresponse()
        r.read()
        assert r.status == 401, f"no token should be 401, got {r.status}"
        c.close()
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        c.request("GET", "/api/v1/version", headers={"X-OC-Token": srv.token, "Host": "evil.example:1"})
        r = c.getresponse()
        r.read()
        assert r.status == 421, f"bad Host should be 421, got {r.status}"
        c.close()
        st, v = jcall("GET", "/api/v1/version")
        assert st == 200 and v["api"] == "1.0", v
        st, sch = jcall("GET", "/api/v1/settings/schema")
        assert st == 200 and any(f["name"] == "mode" for f in sch["fields"])
        st, ns = jcall("POST", "/api/v1/settings/normalise", {"settings": {"tolerance_mm": 8}})
        assert st == 200 and ns["settings"]["mode"] == "optimise"
        settings = ns["settings"]
        st, bad = jcall("POST", "/api/v1/settings/normalise", {"settings": {"tolerance_mm": 999}})
        assert st == 400 and bad["error"]["code"] == "bad_settings"
        say(f"server: port {srv.port}, auth + schema OK")

        st, up = jcall("POST", "/api/v1/uploads")
        assert st == 201
        uid = up["upload_id"]
        st, _, pl = call("PUT", f"/api/v1/uploads/{uid}/files/{path.name}", raw=path.read_bytes())
        assert st == 201, pl
        st, _, pl = call("PUT", f"/api/v1/uploads/{uid}/files/..%2Fevil.txt", raw=b"x")
        assert st == 400, "path traversal must be rejected"
        st, lst = jcall("GET", f"/api/v1/uploads/{uid}")
        assert lst["main_candidates"] == [path.name], lst

        st, sub = jcall("POST", "/api/v1/jobs", {"kind": "load", "source": {"upload_id": uid, "main": path.name},
                                                 "settings": settings, "follow": ["fit", "plan"]})
        assert st == 202, sub
        wait_idle()
        st, allj = jcall("GET", "/api/v1/jobs")
        by = {j["kind"]: j for j in allj["jobs"]}
        for k in ("load", "fit", "plan"):
            assert by[k]["state"] == "done", (k, by[k])
        asset, fit, plan = by["load"]["result"], by["fit"]["result"], by["plan"]["result"]
        say(f"http: load {asset['parts']} parts / {asset['faces']} faces; fit levels {list(fit['levels'])}; "
            f"plan {plan['n_points']} points")

        st, ctype, glb_o = call("GET", asset["urls"]["original_glb"])
        assert st == 200 and glb_o[:4] == b"glTF" and len(glb_o) > 500, "bad original GLB"
        for n in (1, 2, 3):
            st, _, g = call("GET", f"/api/v1/fits/{fit['fit_id']}/lod/{n}.glb")
            assert st == 200 and g[:4] == b"glTF", f"bad LOD {n} GLB"
        assert b"_deviation_mm" in g, "deviation attribute missing from LOD GLB"
        st, ctype, svg = call("GET", f"/api/v1/plans/{plan['plan_id']}.svg")
        assert st == 200 and svg.startswith(b"<svg") and len(svg) > 200 and "svg" in ctype, "bad SVG"
        st, pj = jcall("GET", f"/api/v1/plans/{plan['plan_id']}.json")
        assert st == 200 and pj["outline"] and pj["dims"]["width_mm"] > 0, "bad plan JSON"
        mid = asset["materials"][0]["mid"]
        st, pr = jcall("PATCH", f"/api/v1/assets/{asset['asset_id']}/materials/{mid}", {"color": [0.1, 0.2, 0.3]})
        assert st == 200 and pr["materials_rev"] == 1, pr
        say(f"http: original GLB {len(glb_o)} B, LOD3 GLB {len(g)} B, SVG {len(svg)} B, plan JSON OK")

        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)      # SSE: hello arrives first
        c.request("GET", "/api/v1/events", headers=hdr)
        r = c.getresponse()
        first = r.fp.readline().decode()
        assert r.status == 200 and first.startswith("event: hello"), first
        c.close()

        if have_conv:
            st, bs = jcall("POST", "/api/v1/jobs", {"kind": "build", "asset_id": asset["asset_id"],
                                                    "settings": settings, "fit_id": fit["fit_id"],
                                                    "plan_id": plan["plan_id"]})
            assert st == 202, bs
            wait_idle(600)
            st, j = jcall("GET", f"/api/v1/jobs/{bs['job_id']}")
            assert j["state"] == "done", j
            b = j["result"]
            assert b["gsm_bytes"] > 0 and b["reused"] == {"fit": True, "plan": True}, b
            st, _, z = call("GET", b["urls"]["zip"])
            assert st == 200 and z[:2] == b"PK", "bad zip"
            say(f"http: build {b['gsm_name']} {b['gsm_bytes']} B, zip {len(z)} B")
        else:
            st, e = jcall("POST", "/api/v1/jobs", {"kind": "build", "asset_id": asset["asset_id"], "settings": settings})
            assert st == 412 and e["error"]["code"] == "converter_missing", (st, e)
            say("http: converter missing -> 412 converter_missing, build skipped")
        st, _ = jcall("POST", "/api/v1/shutdown", {})
        assert st == 202
        assert srv.stopping.wait(2), "shutdown did not set stop flag"
    finally:
        srv.close()


def run(argv: list[str]) -> int:
    log = _log_path()
    fh = None
    try:
        fh = open(log, "w", encoding="utf-8", buffering=1)
    except OSError:
        pass
    if sys.stdout is None:      # windowed exe: no console
        sys.stdout = fh or open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = fh or open(os.devnull, "w")

    def say(msg: str):
        line = f"[selftest {time.strftime('%H:%M:%S')}] {msg}"
        if fh:
            fh.write(line + "\n")
        try:
            if sys.stdout is not fh:      # windowed exe: stdout was redirected to the log already
                print(line)
        except Exception:  # noqa: BLE001
            pass

    try:
        out = tempfile.mkdtemp(prefix="oc_selftest_")
        if argv:
            path = Path(argv[0])
        else:
            from objcreator.testobject import make_chair_glb
            path = Path(make_chair_glb(out))
        say(f"asset: {path}")
        if not path.is_file():
            raise FileNotFoundError(path)
        from objcreator import loaders
        from objcreator.model import Settings
        from objcreator.simplify import fit_lods
        from objcreator.plan2d import bake_plan
        from objcreator import build as B
        from objcreator.gdl import library_xml

        s = Settings(title="SelfTest", out_dir=out)
        asset = loaders.load(str(path), s)
        nf = sum(len(p.mesh.faces) for p in asset.parts)
        say(f"loaded: {len(asset.parts)} parts, {nf} faces")
        assert asset.parts and nf > 0, "empty asset"
        lods = fit_lods(asset, s)
        say(f"fit: LOD faces {[sum(len(f.mesh.faces) for f in lods.level(n)) for n in (1, 2, 3)]}, "
            f"tol {lods.tol_medium_mm:.1f} / {lods.tol_simple_mm:.1f} mm")
        assert lods.medium and lods.simple and lods.detailed, "no fits"
        plan = bake_plan(asset, s)
        xml = library_xml(asset, lods, plan, s, [])
        assert "<" in xml and len(xml) > 1000, "bad xml"
        say(f"xml: {len(xml)} chars")
        try:
            B.find_converter()
            have_conv = True
        except FileNotFoundError as e:
            have_conv = False
            say(f"converter not found, compile step skipped ({e})")
        if have_conv:
            res = B.build(asset, s)
            assert Path(res.gsm_path).is_file() and res.gsm_bytes > 0, "no gsm"
            say(f"gsm: {res.gsm_path} {res.gsm_bytes} bytes")

        _server_smoke(path, out, have_conv, say)
        say("OK")
        return 0
    except BaseException:  # noqa: BLE001
        say("FAILED\n" + traceback.format_exc())
        return 1
    finally:
        if fh:
            fh.flush()
