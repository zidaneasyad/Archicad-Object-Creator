"""Jobs: one engine lane (1 thread), supersede rules, cancel, run_load/fit/plan/build/send/save
(docs/V2_API.md sections 6.3, 7, 14.1)."""
from __future__ import annotations
import logging
import threading
import time
import traceback
from pathlib import Path

from objcreator import archicad, build as build_mod, lean, loaders, simplify
from objcreator.archicad import ArchicadLink, TapirError
from objcreator.plan2d import bake_plan
from objcreator.simplify import Cancelled
from . import output, plan_out, settings as S
from .errors import ApiError, err, not_found
from .events import EventBus, now_iso
from .state import AssetRec, BuildRec, FitRec, PlanRec, State, asset_summary, new_id

log = logging.getLogger("objcreator.server")
ENGINE_KINDS = ("load", "fit", "plan", "build", "send", "analyse")
KINDS = ENGINE_KINDS + ("save",)
PROGRESS_MIN_DT = 0.1


class CancelFlag(threading.Event):
    """Event that is also callable: simplify calls .is_set(), plan2d calls cancel() (same as ui/worker.py)."""

    def __call__(self) -> bool:
        return self.is_set()


class Job:
    def __init__(self, kind: str, body: dict, settings: dict | None, asset_id: str | None, parent: str | None):
        self.job_id = new_id("job")
        self.kind, self.body, self.settings = kind, body, settings
        self.asset_id, self.parent = asset_id, parent
        self.state, self.progress, self.message = "queued", 0.0, ""
        self.created, self.started, self.ended = now_iso(), None, None
        self.result = self.error = None
        self.warnings: list = []
        self.cancel = CancelFlag()
        self.cancel_code = "cancelled"
        self._last_emit = 0.0

    def brief(self) -> dict:
        d = {"job_id": self.job_id, "kind": self.kind, "state": self.state, "progress": round(self.progress, 4),
             "message": self.message, "asset_id": self.asset_id}
        if self.parent:
            d["parent"] = self.parent
        return d

    def public(self) -> dict:
        d = self.brief()
        d.update(created=self.created, started=self.started, ended=self.ended, result=self.result,
                 error=self.error, warnings=list(self.warnings))
        return d

    @property
    def finished(self) -> bool:
        return self.state in ("done", "failed", "cancelled")


class JobManager:
    def __init__(self, state: State, bus: EventBus, uploads, ac_status, home: Path):
        self.state, self.bus, self.uploads, self.ac, self.home = state, bus, uploads, ac_status, home
        self.jobs: dict[str, Job] = {}
        self.cv = threading.Condition()
        self._queue: list[Job] = []
        self._running: Job | None = None
        self._stop = False
        self._thread = threading.Thread(target=self._lane, name="oc-engine-lane", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ events
    def _emit(self, job: Job, force: bool = False):
        now = time.monotonic()
        if not force and job.state == "running" and now - job._last_emit < PROGRESS_MIN_DT:
            return
        job._last_emit = now
        self.bus.publish("job", job.public() if job.finished else job.brief())

    def _progress(self, job: Job, frac: float, msg: str = ""):
        job.progress = max(0.0, min(1.0, float(frac)))
        if msg:
            job.message = str(msg)
        self._emit(job)

    # ------------------------------------------------------------------ queries
    def get(self, job_id: str) -> Job:
        j = self.jobs.get(job_id)
        if not j:
            raise not_found("job")
        return j

    def list(self, active: bool = False) -> list[dict]:
        with self.cv:
            return [j.public() for j in self.jobs.values() if not (active and j.finished)]

    def has_active(self) -> bool:
        with self.cv:
            return bool(self._queue or self._running)

    # ------------------------------------------------------------------ submit
    def submit(self, body: dict, parent: str | None = None) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "body must be a JSON object")
        kind = body.get("kind")
        if kind not in KINDS:
            raise ApiError(400, "bad_request", f"kind must be one of {list(KINDS)}")
        sapi = S.normalise(body.get("settings"))[0] if kind != "save" else None
        asset_id = None
        if kind == "load":
            self._validate_source(body.get("source"))
        elif kind in ("fit", "plan", "build", "send", "analyse"):
            asset_id = body.get("asset_id")
            self.state.asset(asset_id)
            if kind == "build":
                for k in ("fit_id", "plan_id"):
                    if body.get(k):
                        (self.state.fit if k == "fit_id" else self.state.plan)(body[k])
            if kind == "send" and body.get("build_id"):
                self.state.build(body["build_id"])
        elif kind == "save":
            b = self.state.build(body.get("build_id"))
            asset_id = b.asset_id
        if kind in ("build", "send"):
            try:
                build_mod.find_converter()
            except FileNotFoundError as e:
                raise ApiError(412, "converter_missing", str(e)) from None
        if kind == "send":
            if body.get("on_conflict") not in (None, "overwrite", "rename"):
                raise ApiError(400, "bad_request", "on_conflict must be 'overwrite' or 'rename'")
            st = self.ac.probe_blocking()
            if not st["tapir"]["connected"]:
                raise ApiError(409, "archicad_not_connected", "Archicad/Tapir not running")
        job = Job(kind, body, sapi, asset_id, parent)
        with self.cv:
            sup = self._supersede(job) if kind in ENGINE_KINDS else []
            self.jobs[job.job_id] = job
            if kind in ENGINE_KINDS:
                r = self._running
                if r and r is not job and r.kind == "load" and r.state == "cancelled":
                    job.message = "waiting for cancelled load to finish"
                self._queue.append(job)
                self.cv.notify_all()
        self._emit(job, force=True)
        if kind == "save":
            threading.Thread(target=self._run, args=(job,), name="oc-save", daemon=True).start()
        self._trim_history()
        return {"job_id": job.job_id, "state": job.state, "superseded": [j.job_id for j in sup]}

    def _validate_source(self, src):
        if not isinstance(src, dict):
            raise ApiError(400, "bad_request", "source: {upload_id, main} or {path}")
        if "upload_id" in src:
            self.uploads.resolve_main(src["upload_id"], src.get("main", ""))
        elif isinstance(src.get("path"), str):
            ext = Path(src["path"]).suffix.lower()
            if ext not in loaders.SUPPORTED:
                raise ApiError(415, "unsupported_file", f"unsupported file type {ext!r}",
                               {"supported": loaders.SUPPORTED})
        else:
            raise ApiError(400, "bad_request", "source: {upload_id, main} or {path}")

    def _trim_history(self):
        with self.cv:
            done = [k for k, j in self.jobs.items() if j.finished]
            for k in done[:-200]:
                self.jobs.pop(k, None)

    # ------------------------------------------------------------------ supersede / cancel
    def _supersede(self, new: Job) -> list[Job]:
        """Caller holds self.cv. Cancels what the new job replaces; returns those jobs."""
        out = []
        live = list(self._queue) + ([self._running] if self._running and not self._running.finished else [])
        for j in live:
            if new.kind == "load":
                hit = True
            elif new.kind == "fit":
                hit = j.kind in ("fit", "plan") and j.asset_id == new.asset_id
            elif new.kind == "plan":
                hit = j.kind == "plan" and j.asset_id == new.asset_id
            elif new.kind == "analyse":
                hit = j.kind == "analyse" and j.asset_id == new.asset_id
            else:
                hit = False
            if hit:
                self._cancel_locked(j, "superseded")
                out.append(j)
        return out

    def _cancel_locked(self, j: Job, code: str):
        if j.finished:
            return
        j.cancel_code = code
        j.cancel.set()
        if j in self._queue:
            self._queue.remove(j)
            self._finish(j, "cancelled", error=err(code, "superseded by a newer job" if code == "superseded"
                                                   else "cancelled"))
        elif j.kind == "load":                          # loaders.load has no cancel: mark now, thread runs out
            self._finish(j, "cancelled", error=err(code, "superseded by a newer job" if code == "superseded"
                                                   else "cancelled"))

    def cancel(self, job_id: str) -> Job:
        j = self.get(job_id)
        with self.cv:
            if not j.finished:
                self._cancel_locked(j, "cancelled")
        return j

    def _finish(self, j: Job, state: str, result=None, error=None):
        j.state, j.ended = state, now_iso()
        if state == "done":
            j.progress, j.result = 1.0, result
        if error is not None:
            j.error = error
        self._emit(j, force=True)

    # ------------------------------------------------------------------ lane
    def _lane(self):
        while True:
            with self.cv:
                while not self._queue and not self._stop:
                    self.cv.wait()
                if self._stop:
                    return
                job = self._queue.pop(0)
                self._running = job
                job.state, job.started = "running", now_iso()
                if job.message.startswith("waiting"):
                    job.message = ""
            self._emit(job, force=True)
            try:
                self._run(job)
            finally:
                with self.cv:
                    self._running = None
                    self.cv.notify_all()

    def _run(self, job: Job):
        rec = None
        if job.kind in ("fit", "plan", "build", "send", "save", "analyse"):
            try:
                rec = self.state.asset(job.asset_id)
                with self.state.lock:
                    rec.busy += 1
            except ApiError as e:
                self._finish(job, "failed", error=e.body()["error"])
                return
        try:
            fn = getattr(self, "_do_" + job.kind)
            result = fn(job)
            if job.finished:                              # cancelled while running (load): result dropped
                return
            if job.cancel.is_set():
                self._finish(job, "cancelled", error=err(job.cancel_code, "cancelled"))
            else:
                self._finish(job, "done", result=result)
        except Cancelled:
            self._finish(job, "cancelled", error=err(job.cancel_code, "superseded by a newer job"
                                                     if job.cancel_code == "superseded" else "cancelled"))
        except ApiError as e:
            self._finish(job, "failed", error=e.body()["error"])
        except BaseException as e:                       # noqa: BLE001 - surfaced as a failed job
            if job.finished:
                return
            self._finish(job, "failed", error=self._map(job, e))
        finally:
            if rec is not None:
                with self.state.lock:
                    rec.busy -= 1
                    idle = rec.busy == 0
                if idle and self.state.flush_pending(rec):
                    self.bus.publish("asset", {"asset_id": rec.asset_id, "materials_rev": rec.materials_rev})

    def _map(self, job: Job, e: BaseException) -> dict:
        tb = traceback.format_exc()
        log.error("job %s (%s) failed:\n%s", job.job_id, job.kind, tb)
        msg = f"{type(e).__name__}: {e}"
        if isinstance(e, FileNotFoundError) and ("LP_XMLConverter" in str(e) or "OC_LPXML" in str(e)):
            return err("converter_missing", str(e))
        if isinstance(e, TapirError):
            return err("tapir_error", str(e))
        if job.kind == "load":
            return err("load_failed", msg, {"type": type(e).__name__})
        if job.kind in ("build", "send") and isinstance(e, RuntimeError) and "LP_XMLConverter" in str(e):
            return err("compile_failed", str(e), {"log_tail": str(e)[-800:]})
        return err("engine_error", msg, {"type": type(e).__name__, "trace_tail": tb[-800:]})

    # ------------------------------------------------------------------ job bodies
    def _do_load(self, job: Job) -> dict:
        src = job.body["source"]
        path = self.uploads.resolve_main(src["upload_id"], src.get("main", "")) if "upload_id" in src \
            else Path(src["path"])
        aid = new_id("as")
        s = S.to_engine(job.settings, out_dir=str(self.state.asset_dir(aid)), default_name=path.name)
        self._progress(job, 0.0, "loading")
        asset = loaders.load(str(path), s)
        if job.cancel.is_set():
            return {}
        simplify.merge_duplicate_materials(asset)
        lk, _, _ = S.keys(job.settings, str(path))
        rec = AssetRec(asset_id=aid, asset=asset, source_name=path.name, source_path=str(path),
                       default_name=archicad.sanitize_name(path.name), load_key=lk, settings=job.settings,
                       dir=self.state.asset_dir(aid))
        State.init_mids(rec)
        if job.cancel.is_set():                  # cancelled/superseded during merge: register nothing, queue no follow-ups
            return {}
        for gone in self.state.add_asset(rec):
            self.bus.publish("asset", {"asset_id": gone, "evicted": True})
        job.asset_id = aid
        for k in job.body.get("follow") or []:
            if k in ("fit", "plan", "analyse"):
                try:
                    self.submit({"kind": k, "asset_id": aid, "settings": job.settings}, parent=job.job_id)
                except ApiError:
                    log.exception("follow job %s failed to enqueue", k)
        return asset_summary(rec)

    def _do_fit(self, job: Job) -> dict:
        rec = self.state.asset(job.asset_id)
        sapi = job.settings
        s = S.to_engine(sapi, default_name=rec.default_name)
        _, fk, _ = S.keys(sapi, rec.source_path, rec.load_key)
        self._lean(rec, s, sapi, job)
        part_mids, obj_mid = State.mid_snapshot(rec)
        prog = lambda f, m="": self._progress(job, f, m)             # noqa: E731
        if sapi["mode"] == "asis":                # pre-decimated scan: the full-resolution meshes (never reduced)
            if loaders.is_reduced(rec.asset) and rec.asset.full_parts is None:
                self._progress(job, 0.0, "loading full resolution")
            full = loaders.full_asset(rec.asset, s)
            fits, warns, tol = simplify.fit_parts_ex(full, s, progress=prog, cancel=job.cancel)
            del full
        else:
            fits = simplify.fit_lods(rec.asset, s, progress=prog, cancel=job.cancel)
            warns, tol = list(fits.warnings), fits.tol_medium_mm
        State.remap_after_fit(rec, part_mids, obj_mid)
        fr = FitRec(fit_id=new_id("fit"), asset_id=rec.asset_id, key=fk, mode=sapi["mode"], fits=fits,
                    warnings=list(warns), tol_mm=float(tol), budget_bytes=s.budget_bytes,
                    materials_rev=rec.materials_rev)
        self.state.add(self.state.fits, fr.fit_id, fr)
        job.warnings = list(warns)
        return fit_summary(rec, fr)

    def _lean(self, rec: AssetRec, s, sapi: dict, job: Job):
        """settings.lean: lossless clean of the stored asset, once per target (parts / full). Lossless, so it is
        not undone when lean is switched off again. Keeps mids stable (merged / dropped materials are aliased)."""
        if not sapi.get("lean"):
            return None
        part_mids, obj_mid = State.mid_snapshot(rec)
        nmat = len(rec.asset.materials)
        self._progress(job, 0.0, "lean")
        rep = lean.ensure(rec.asset, s, work_dir=str(rec.dir / "lean"))
        if rep is None:
            return None
        State.remap_after_fit(rec, part_mids, obj_mid)
        if len(rec.asset.materials) != nmat:
            rec.materials_rev += 1
        rec.lean_report = dict(rep.to_dict(), asset_id=rec.asset_id)
        with rec.cache_lock:
            rec.glb_cache.clear()
        self.bus.publish("asset", {"asset_id": rec.asset_id, "materials_rev": rec.materials_rev, "lean": True})
        return rep

    def _do_analyse(self, job: Job) -> dict:
        """LeanReport of what a lossless clean would remove (no mutation; as-is on a pre-decimated scan loads the
        full-resolution meshes first)."""
        rec = self.state.asset(job.asset_id)
        s = S.to_engine(job.settings, default_name=rec.default_name)
        self._progress(job, 0.05, "analysing")
        rep = lean.analyse(rec.asset, s)
        rec.lean_report = dict(rep.to_dict(), asset_id=rec.asset_id)
        return rec.lean_report

    def _do_plan(self, job: Job) -> dict:
        rec = self.state.asset(job.asset_id)
        s = S.to_engine(job.settings, default_name=rec.default_name)
        _, _, pk = S.keys(job.settings, rec.source_path, rec.load_key)
        plan = bake_plan(rec.asset, s, progress=lambda f, m="": self._progress(job, f, m), cancel=job.cancel)
        pr = PlanRec(plan_id=new_id("pl"), asset_id=rec.asset_id, key=pk, plan=plan,
                     height_m=float(rec.asset.extents[2]))
        self.state.add(self.state.plans, pr.plan_id, pr)
        return plan_out.plan_summary(plan, pr.plan_id, rec.asset_id)

    # ---- build / send
    def _make_build(self, job: Job, rec: AssetRec, sapi: dict, fit_id, plan_id, lo: float, hi: float) -> BuildRec:
        bid = new_id("bd")
        out = self.state.build_dir(bid)
        s = S.to_engine(sapi, out_dir=str(out), default_name=rec.default_name)
        _, fk, pk = S.keys(sapi, rec.source_path, rec.load_key)
        fits = plan = None
        fit_warns: list = []
        reused = {"fit": False, "plan": False}
        if fit_id:
            fr = self.state.fit(fit_id)
            if fr.asset_id == rec.asset_id and fr.key == fk and fr.mode == sapi["mode"]:
                fits, reused["fit"], fit_warns = fr.fits, True, list(fr.warnings)
        if plan_id:
            pr = self.state.plan(plan_id)
            if pr.asset_id == rec.asset_id and pr.key == pk:
                plan, reused["plan"] = pr.plan, True
        prog = lambda f, m="": self._progress(job, lo + (hi - lo) * f, m)        # noqa: E731
        self._lean(rec, s, sapi, job)
        if sapi["mode"] == "asis":
            fn = getattr(build_mod, "build_asis", None)
            if fn is not None:
                res = fn(rec.asset, s, progress=prog, cancel=job.cancel, fits=fits, plan=plan)
                if fit_warns:                    # build_asis only reports fit warnings when it fits itself
                    res.warnings = list(dict.fromkeys(fit_warns + list(res.warnings)))
            else:                                    # legacy single-level path: refits and re-bakes (spec gap G1)
                res = build_mod.build(rec.asset, s, progress=prog, cancel=job.cancel)
                reused = {"fit": False, "plan": False}
        else:
            res = build_mod.build(rec.asset, s, progress=prog, cancel=job.cancel, lods=fits, plan=plan)
        br = BuildRec(build_id=bid, asset_id=rec.asset_id, settings=dict(sapi), result=res, out_dir=out,
                      reused=reused, mode=sapi["mode"], name=s.title)
        self.state.add(self.state.builds, bid, br)
        job.warnings = list(res.warnings)
        return br

    def _do_build(self, job: Job) -> dict:
        rec = self.state.asset(job.asset_id)
        br = self._make_build(job, rec, job.settings, job.body.get("fit_id"), job.body.get("plan_id"), 0.0, 1.0)
        return build_summary(br, rec)

    def _do_send(self, job: Job) -> dict:
        rec = self.state.asset(job.asset_id)
        br = None
        if job.body.get("build_id"):
            b = self.state.build(job.body["build_id"])
            if b.asset_id == rec.asset_id and b.settings == job.settings:
                br = b
        if br is None:
            br = self._make_build(job, rec, job.settings, None, None, 0.0, 0.8)
        self._progress(job, 0.85, "Embedding...")
        link = ArchicadLink()
        if not link.connect():
            raise ApiError(409, "archicad_not_connected", "Archicad/Tapir not running")
        embed = link.embed(br.result, br.name, overwrite=job.body.get("on_conflict") == "overwrite")             # embed only: ArchicadLink.place is never called
        return {"build": build_summary(br, rec), "embed": embed}

    def _do_save(self, job: Job) -> dict:
        b = self.state.build(job.body.get("build_id"))
        folder = job.body.get("folder") or osutil_prefs(self.home)["save_folder"]
        if not isinstance(folder, str) or not folder.strip():
            raise ApiError(400, "bad_request", "folder required")
        res = output.save(b, folder, bool(job.body.get("overwrite", False)), bool(job.body.get("include_xml", False)))
        try:
            from .osutil import save_prefs
            save_prefs(self.home, {"save_folder": res["folder"]})
        except Exception:                                   # noqa: BLE001 - prefs are a convenience
            pass
        return res

    # ------------------------------------------------------------------ shutdown
    def shutdown(self):
        with self.cv:
            for j in list(self._queue) + ([self._running] if self._running else []):
                if j and not j.finished:
                    j.cancel.set()
            self._stop = True
            self.cv.notify_all()


def osutil_prefs(home: Path) -> dict:
    from .osutil import load_prefs
    return load_prefs(home)


# ---------------------------------------------------------------------- summaries
def _faces(fits) -> int:
    return int(sum(len(f.mesh.faces) for f in fits))


def _src_faces(rec: AssetRec, mode: str) -> int:
    a = rec.asset
    if mode == "asis" and loaders.is_reduced(a) and a.full_parts is not None:     # as-is 3D = full resolution
        return int(sum(len(p.mesh.faces) for p in loaders.full_asset(a, merge=False).parts))
    return int(sum(len(p.mesh.faces) for p in a.parts))


def fit_summary(rec: AssetRec, fr: FitRec) -> dict:
    src_faces = _src_faces(rec, fr.mode)
    if fr.mode == "asis":
        lv = {"1": {"name": "As-is", "faces": _faces(fr.fits), "est_bytes": int(sum(f.est_bytes for f in fr.fits)),
                    "heat_max_mm": 1.0, "ratio": 1.0}}
        total = lv["1"]["est_bytes"]
        tol_med = tol_sim = None
    else:
        L = fr.fits
        tm, ts = float(L.tol_medium_mm), float(L.tol_simple_mm)
        lv = {"1": {"name": "Detailed", "faces": _faces(L.detailed), "est_bytes": L.est_bytes(1),
                    "heat_max_mm": max(tm, 1.0), "ratio": float(L.detailed_ratio)},
              "2": {"name": "Medium", "faces": _faces(L.medium), "est_bytes": L.est_bytes(2), "heat_max_mm": tm},
              "3": {"name": "Simple", "faces": _faces(L.simple), "est_bytes": L.est_bytes(3), "heat_max_mm": ts}}
        total, tol_med, tol_sim = L.est_bytes(), tm, ts
    return {"fit_id": fr.fit_id, "asset_id": fr.asset_id, "mode": fr.mode, "levels": lv, "src_faces": src_faces,
            "est_total_bytes": int(total), "budget_bytes": int(fr.budget_bytes or 0), "tol_medium_mm": tol_med,
            "tol_simple_mm": tol_sim, "warnings": list(fr.warnings), "materials_rev": fr.materials_rev}


def build_summary(br: BuildRec, rec: AssetRec | None = None) -> dict:
    r = br.result
    gsm = Path(r.gsm_path)
    budget = int(S.to_engine(br.settings).budget_bytes or 0)
    return {"build_id": br.build_id, "asset_id": br.asset_id, "mode": br.mode, "name": br.name,
            "gsm_name": gsm.name, "gsm_bytes": int(r.gsm_bytes), "budget_bytes": budget,
            "over_budget": bool(budget > 0 and r.gsm_bytes > budget),
            "lod_bytes": {str(k): int(v) for k, v in (r.lod_bytes or {}).items()},
            "src_faces": int(r.src_faces), "out_faces": int(r.out_faces),
            "tolerance_used_mm": float(r.tolerance_used_mm),
            "textures": sorted({Path(t.name or t.path).name for t in r.textures}),
            "warnings": list(r.warnings), "reused": dict(br.reused), "files": output.file_names(br),
            "urls": {"zip": f"/api/v1/builds/{br.build_id}/download.zip"}}
