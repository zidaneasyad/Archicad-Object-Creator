"""model.Plan2D -> JSON and SVG (docs/V2_API.md section 9). Plan coordinates = engine XY, metres."""
from __future__ import annotations
import numpy as np

R = 4          # 0.1 mm


def _pts(a) -> list:
    return np.round(np.asarray(a, dtype=float)[:, :2], R).tolist()


def bbox(plan) -> tuple[np.ndarray, np.ndarray] | None:
    arrs = [np.asarray(a)[:, :2] for a in list(plan.outline) + list(plan.inner) if len(a)]
    if not arrs:
        return None
    allp = np.concatenate(arrs)
    return allp.min(0), allp.max(0)


def plan_json(plan, plan_id: str, height_m: float = 0.0) -> dict:
    bb = bbox(plan)
    lo, hi = (bb if bb else (np.zeros(2), np.zeros(2)))
    w, d = float(hi[0] - lo[0]), float(hi[1] - lo[1])
    return {"plan_id": plan_id, "units": "m", "res_mm": round(float(plan.res_mm), 3), "quality": plan.quality,
            "n_points": int(plan.n_points),
            "bbox": {"min": [round(float(lo[0]), R), round(float(lo[1]), R)],
                     "max": [round(float(hi[0]), R), round(float(hi[1]), R)]},
            "outline": [_pts(r) for r in plan.outline if len(r)],
            "inner": [{"pts": _pts(p), "closed": bool(plan.is_closed(i)),
                       "z": round(float(plan.inner_z[i]), 4) if i < len(plan.inner_z) else 0.0}
                      for i, p in enumerate(plan.inner) if len(p)],
            "fills": [[_pts(r) for r in region] for region in plan.fills],
            "dims": {"width_mm": round(w * 1000, 1), "depth_mm": round(d * 1000, 1),
                     "height_mm": round(height_m * 1000, 1), "A": round(w, 4), "B": round(d, 4),
                     "ZZYZX": round(height_m, 4)}}


def plan_summary(plan, plan_id: str, asset_id: str) -> dict:
    bb = bbox(plan)
    return {"plan_id": plan_id, "asset_id": asset_id, "res_mm": round(float(plan.res_mm), 3),
            "quality": plan.quality, "n_points": int(plan.n_points),
            "bbox_m": ({"min": [float(x) for x in bb[0]], "max": [float(x) for x in bb[1]]} if bb else None),
            "urls": {"json": f"/api/v1/plans/{plan_id}.json", "svg": f"/api/v1/plans/{plan_id}.svg"}}


def _d(a, close: bool) -> str:
    p = np.round(np.asarray(a, dtype=float)[:, :2] * 1000.0, 1)
    if not len(p):
        return ""
    s = "M" + " L".join(f"{x:g} {y:g}" for x, y in p)
    return s + ("Z" if close else "")


def plan_svg(plan, height_m: float = 0.0) -> str:
    bb = bbox(plan)
    if bb is None:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"></svg>'
    lo, hi = bb[0] * 1000.0, bb[1] * 1000.0
    w, d = hi[0] - lo[0], hi[1] - lo[1]
    pad = max(w, d) * 0.12 + 10
    # y flipped once by the group transform: viewBox y spans -(hi_y+pad) .. -(lo_y-pad)
    vb = (lo[0] - pad, -(hi[1] + pad), w + 2 * pad, d + 2 * pad)
    fs = max(w, d) / 40.0
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb[0]:.1f} {vb[1]:.1f} {vb[2]:.1f} {vb[3]:.1f}">',
           '<g transform="scale(1,-1)">']
    fill_d = " ".join(_d(r, True) for region in plan.fills for r in region)
    out.append(f'<g class="oc-fill"><path d="{fill_d}" fill="#c9ced6" fill-opacity="0.55" fill-rule="evenodd" '
               'stroke="none"/></g>')
    inner = []
    for i, p in enumerate(plan.inner):
        if len(p) < 2:
            continue
        z = plan.inner_z[i] if i < len(plan.inner_z) else 0.0
        inner.append(f'<path d="{_d(p, plan.is_closed(i))}" data-z="{float(z):g}"/>')
    out.append('<g class="oc-inner" fill="none" stroke="#5b6270" stroke-width="0.8" '
               f'vector-effect="non-scaling-stroke">{"".join(inner)}</g>')
    outl = "".join(f'<path d="{_d(r, True)}"/>' for r in plan.outline if len(r) > 1)
    out.append('<g class="oc-outline" fill="none" stroke="#1d2129" stroke-width="1.8" '
               f'vector-effect="non-scaling-stroke">{outl}</g>')
    # dimension lines (bbox width below, depth right); text un-flipped by a local scale(1,-1)
    y0, x1 = lo[1] - pad * 0.5, hi[0] + pad * 0.5
    out.append(
        '<g class="oc-dims" stroke="#2f6fed" fill="#2f6fed" stroke-width="0.8" vector-effect="non-scaling-stroke">'
        f'<path d="M{lo[0]:g} {y0:g} L{hi[0]:g} {y0:g}"/><path d="M{x1:g} {lo[1]:g} L{x1:g} {hi[1]:g}"/>'
        f'<text x="{(lo[0] + hi[0]) / 2:g}" y="{-(y0 - fs * 0.4):g}" font-size="{fs:g}" text-anchor="middle" '
        f'stroke="none" transform="scale(1,-1)">{w:.0f}</text>'
        f'<text x="{x1 + fs * 0.4:g}" y="{-((lo[1] + hi[1]) / 2):g}" font-size="{fs:g}" stroke="none" '
        f'transform="scale(1,-1)">{d:.0f}</text></g>')
    k = max(w, d) * 0.03
    out.append(f'<g class="oc-origin" stroke="#e5534b" stroke-width="0.8" vector-effect="non-scaling-stroke">'
               f'<path d="M{-k:g} 0 L{k:g} 0 M0 {-k:g} L0 {k:g}"/></g>')
    out.append("</g></svg>")
    return "".join(out)
