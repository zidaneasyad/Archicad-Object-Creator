"""Registry of assets / fits / plans / builds, stable material ids, retention, workdir (docs/V2_API.md section 5)."""
from __future__ import annotations
import collections
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ApiError, not_found

KEEP_ASSETS = 3


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@dataclass
class AssetRec:
    asset_id: str
    asset: Any                                   # model.Asset
    source_name: str
    source_path: str
    default_name: str
    load_key: str
    settings: dict
    dir: Path
    mids: list = field(default_factory=list)     # mid per index into asset.materials
    aliases: dict = field(default_factory=dict)  # merged-away mid -> surviving mid
    materials_rev: int = 0
    busy: int = 0
    pending: list = field(default_factory=list)  # material edits queued while a job holds the asset
    glb_cache: dict = field(default_factory=dict)
    cache_lock: Any = field(default_factory=threading.RLock)
    lean_report: Any = None                      # last LeanReport dict (job kind "analyse" or applied lean)

    def resolve_mid(self, mid: str) -> int:
        mid = self.aliases.get(mid, mid)
        if mid in self.mids:
            return self.mids.index(mid)
        raise not_found("material")


@dataclass
class FitRec:
    fit_id: str
    asset_id: str
    key: str
    mode: str
    fits: Any                                    # LodFits or list[Fit]
    warnings: list
    tol_mm: float
    budget_bytes: int
    materials_rev: int
    glb_cache: dict = field(default_factory=dict)


@dataclass
class PlanRec:
    plan_id: str
    asset_id: str
    key: str
    plan: Any                                    # Plan2D
    height_m: float
    cache: dict = field(default_factory=dict)


@dataclass
class BuildRec:
    build_id: str
    asset_id: str
    settings: dict
    result: Any                                  # BuildResult
    out_dir: Path
    reused: dict
    mode: str
    name: str


class State:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        self.lock = threading.RLock()
        self.assets: "collections.OrderedDict[str, AssetRec]" = collections.OrderedDict()
        self.fits: dict[str, FitRec] = {}
        self.plans: dict[str, PlanRec] = {}
        self.builds: dict[str, BuildRec] = {}
        self.evicted: set[str] = set()
        for sub in ("uploads", "assets", "builds"):
            (workdir / sub).mkdir(parents=True, exist_ok=True)

    # ---- dirs
    def asset_dir(self, asset_id: str) -> Path:
        d = self.workdir / "assets" / asset_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def build_dir(self, build_id: str) -> Path:
        d = self.workdir / "builds" / build_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---- lookups (404 unknown, 410 evicted)
    def _get(self, table: dict, key: str, what: str):
        with self.lock:
            if key in table:
                return table[key]
            if key in self.evicted:
                raise ApiError(410, "evicted", f"{what} was dropped from memory")
        raise not_found(what)

    def asset(self, aid: str) -> AssetRec:
        return self._get(self.assets, aid, "asset")

    def fit(self, fid: str) -> FitRec:
        return self._get(self.fits, fid, "fit")

    def plan(self, pid: str) -> PlanRec:
        return self._get(self.plans, pid, "plan")

    def build(self, bid: str) -> BuildRec:
        return self._get(self.builds, bid, "build")

    # ---- registration + retention
    def add_asset(self, rec: AssetRec) -> list[str]:
        """Register; evict the oldest beyond KEEP_ASSETS. -> evicted asset ids."""
        gone: list[str] = []
        with self.lock:
            self.assets[rec.asset_id] = rec
            while len(self.assets) > KEEP_ASSETS:
                oid, _ = next(iter(self.assets.items()))
                self._drop_asset(oid)
                gone.append(oid)
        return gone

    def _drop_asset(self, aid: str):
        rec = self.assets.pop(aid, None)
        self.evicted.add(aid)
        for table in (self.fits, self.plans, self.builds):
            for k in [k for k, v in table.items() if v.asset_id == aid]:
                table.pop(k)
                self.evicted.add(k)
                if table is self.builds:
                    shutil.rmtree(self.workdir / "builds" / k, ignore_errors=True)
        if rec:
            shutil.rmtree(rec.dir, ignore_errors=True)

    def delete_asset(self, aid: str):
        with self.lock:
            self.asset(aid)
            self._drop_asset(aid)

    def add(self, table: dict, key: str, rec):
        with self.lock:
            if rec.asset_id in self.assets:
                table[key] = rec
            else:
                raise ApiError(410, "evicted", "asset was dropped while the job ran")

    # ---- materials
    def edit_material(self, rec: AssetRec, mid: str, color=None, transparency=None) -> bool:
        """-> True if applied now, False if queued until the running job ends."""
        idx = rec.resolve_mid(mid)
        if color is not None:
            if (not isinstance(color, list) or len(color) != 3
                    or not all(isinstance(c, (int, float)) and 0 <= c <= 1 for c in color)):
                raise ApiError(400, "bad_request", "color: [r,g,b] sRGB 0..1")
        if transparency is not None and not (isinstance(transparency, (int, float)) and 0 <= transparency <= 1):
            raise ApiError(400, "bad_request", "transparency: 0..1")
        with self.lock:
            if rec.busy:
                rec.pending.append((mid, color, transparency))
                return False
            self._apply_edit(rec, idx, color, transparency)
            return True

    @staticmethod
    def _apply_edit(rec: AssetRec, idx: int, color, transparency):
        m = rec.asset.materials[idx]
        if color is not None:
            m.color = tuple(float(c) for c in color)
        if transparency is not None:
            m.transparency = float(transparency)
        rec.materials_rev += 1
        rec.glb_cache.clear()

    def flush_pending(self, rec: AssetRec) -> bool:
        with self.lock:
            pend, rec.pending = rec.pending, []
            for mid, color, tr in pend:
                try:
                    self._apply_edit(rec, rec.resolve_mid(mid), color, tr)
                except ApiError:
                    pass
            return bool(pend)

    # ---- mids
    @staticmethod
    def init_mids(rec: AssetRec):
        rec.mids = [f"m{i}" for i in range(len(rec.asset.materials))]

    @staticmethod
    def remap_after_fit(rec: AssetRec, part_mids: list, obj_mid: dict):
        """merge_duplicate_materials / lean may have shrunk asset.materials (merged, unused dropped) or dropped parts:
        follow object identity, alias merged-away mids. part_mids: [(part, mid)] from mid_snapshot."""
        new = [obj_mid.get(id(m)) for m in rec.asset.materials]
        if any(x is None for x in new):                      # unknown object: keep positional mids where possible
            new = [x or (rec.mids[i] if i < len(rec.mids) else f"m{i}") for i, x in enumerate(new)]
        alive = {id(p) for p in rec.asset.parts}
        for p, old in part_mids:
            if id(p) not in alive:                           # part dropped (lean: hidden shell)
                continue
            surv = new[p.material] if p.material < len(new) else old
            if surv != old:
                rec.aliases[old] = surv
        rec.mids = new

    @staticmethod
    def mid_snapshot(rec: AssetRec) -> tuple[list, dict]:
        obj_mid = {id(m): rec.mids[i] for i, m in enumerate(rec.asset.materials) if i < len(rec.mids)}
        part_mids = [(p, rec.mids[p.material] if p.material < len(rec.mids) else "m0") for p in rec.asset.parts]
        return part_mids, obj_mid

    # ---- cleanup
    def cleanup(self):
        shutil.rmtree(self.workdir, ignore_errors=True)


# ---- summaries (JSON shapes of section 6.4)
def asset_summary(rec: AssetRec) -> dict:
    a = rec.asset
    faces = int(sum(len(p.mesh.faces) for p in a.parts))
    ext = [float(x) * 1000.0 for x in a.extents]
    mats = []
    for i, m in enumerate(a.materials):
        mid = rec.mids[i] if i < len(rec.mids) else f"m{i}"
        tex = None
        if m.texture:
            tex = {"name": Path(m.texture.name or m.texture.path).name,
                   "url": f"/api/v1/assets/{rec.asset_id}/textures/{mid}"}
        mats.append({"mid": mid, "name": m.name, "color": [float(c) for c in m.color[:3]],
                     "transparency": float(m.transparency), "texture": tex, "source_of_colour": m.source_of_colour})
    reduced = bool(a.__dict__.get("_decimated"))
    return {"asset_id": rec.asset_id, "source": {"name": rec.source_name, "path": rec.source_path},
            "parts": len(a.parts), "faces": faces, "extents_mm": [round(x, 1) for x in ext],
            "working_copy": {"reduced": reduced, "source_faces": int(a.__dict__.get("full_faces", faces)),
                             "full_loaded": a.full_parts is not None, "note": a.__dict__.get("load_note", "")},
            "lean_applied": sorted(a.__dict__.get("lean_applied", set())),
            "detected": {"unit": a.unit_guess, "up": a.up_guess, "note": a.__dict__.get("unit_note", "")},
            "scene_warning": bool(faces > 300000 or max(ext) / 1000.0 > 3 or len(a.parts) > 100),
            "default_name": rec.default_name, "materials": mats, "aliases": dict(rec.aliases),
            "materials_rev": rec.materials_rev,
            "urls": {"original_glb": f"/api/v1/assets/{rec.asset_id}/original.glb"}}
