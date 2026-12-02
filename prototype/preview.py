"""Side-by-side preview: original | hybrid coloured by mode | plan outline. Z-buffer render, per-mesh colours."""
import sys, json, pickle, numpy as np
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
from shapely.geometry import Polygon
from shapely.ops import unary_union

COL = {"orig": (0.78, 0.76, 0.72), "prism": (0.35, 0.55, 0.85), "box": (0.45, 0.75, 0.45), "mesh": (0.92, 0.62, 0.35)}


def render(meshes, cols, size=700, elev=20, azim=-60):
    V = np.vstack([m.vertices for m in meshes]); F, C, off = [], [], 0
    for m, c in zip(meshes, cols):
        F.append(m.faces + off); C += [c] * len(m.faces); off += len(m.vertices)
    F, C = np.vstack(F), np.array(C)
    e, a = np.radians(elev), np.radians(azim)
    d = np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
    r = np.cross([0, 0, 1], d); r /= np.linalg.norm(r); u = np.cross(d, r)
    P = np.c_[V @ r, V @ u, V @ d]; lo, hi = P[:, :2].min(0), P[:, :2].max(0)
    s = (size - 40) / (hi - lo).max(); xy = (P[:, :2] - lo) * s + 20
    img = np.ones((size, size, 3)); zb = np.full((size, size), -np.inf); fid = np.full((size, size), -1)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]); nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
    L = np.array([0.4, -0.6, 0.7]); L /= np.linalg.norm(L); shade = 0.45 + 0.55 * np.abs(nrm @ L)
    for t, f in enumerate(F):
        p = xy[f]; z = P[f, 2]
        x0, y0 = np.maximum(np.floor(p.min(0)).astype(int), 0); x1, y1 = np.minimum(np.ceil(p.max(0)).astype(int), size - 1)
        if x1 < x0 or y1 < y0: continue
        X, Y = np.meshgrid(np.arange(x0, x1 + 1) + .5, np.arange(y0, y1 + 1) + .5)
        (ax, ay), (bx, by), (cx, cy) = p; den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(den) < 1e-9: continue
        w0 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / den; w1 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / den
        msk = (w0 >= -1e-6) & (w1 >= -1e-6) & (1 - w0 - w1 >= -1e-6)
        zz = w0 * z[0] + w1 * z[1] + (1 - w0 - w1) * z[2]
        sub = zb[y0:y1 + 1, x0:x1 + 1]; upd = msk & (zz > sub); sub[upd] = zz[upd]
        img[y0:y1 + 1, x0:x1 + 1][upd] = C[t] * shade[t]; fid[y0:y1 + 1, x0:x1 + 1][upd] = t
    # crease/silhouette lines: normal change between neighbouring pixels
    N = np.where(fid[..., None] >= 0, nrm[fid], 0)
    edge = np.zeros(fid.shape, bool)
    for ax_ in (0, 1):
        dn = 1 - (N * np.roll(N, 1, ax_)).sum(-1); edge |= (dn > 0.35) | ((fid >= 0) != (np.roll(fid, 1, ax_) >= 0))
    img[edge] *= 0.3
    return img[::-1]


def plan(ax, meshes, cols, title):
    for m, c in zip(meshes, cols):
        T = m.vertices[m.faces][:, :, :2]
        g = unary_union([Polygon(t) for t in T if Polygon(t).area > 1e-10]).buffer(0)
        for p in ([g] if g.geom_type == "Polygon" else g.geoms):
            x, y = p.exterior.xy; ax.plot(x, y, color="k", lw=0.6); ax.fill(x, y, color=c, alpha=0.25)
    ax.set_aspect("equal"); ax.axis("off"); ax.set_title(title, fontsize=10)


if __name__ == "__main__":
    out = sys.argv[1]; d = pickle.load(open(out + "/fits.pkl", "rb")); rep = json.load(open(out + "/report.json"))
    o = d["orig"]; ms = [m for _, m in d["fits"]]; cs = [COL[k] for k, _ in d["fits"]]
    fig, axs = plt.subplots(2, 2, figsize=(13, 13))
    axs[0, 0].imshow(render([o], [COL["orig"]])); axs[0, 0].set_title(f"Original  {rep['src_faces']} tris", fontsize=11)
    axs[0, 1].imshow(render(ms, cs)); axs[0, 1].set_title(
        f"Hybrid  {rep['out_faces']} tris  |  .gsm {rep['gsm_bytes']/1024:.0f} KB / 2048 KB  |  tol {rep['tol_mm']:.0f} mm", fontsize=11)
    axs[1, 0].imshow(render(ms, cs, elev=0, azim=0)); axs[1, 0].set_title("Hybrid - side elevation", fontsize=10)
    ax = axs[1, 1]; outline, inner = d["plan2d"]
    for p in inner: q = np.vstack([p, p[:1]]); ax.plot(q[:, 0], q[:, 1], color="0.35", lw=0.7)
    for p in outline: q = np.vstack([p, p[:1]]); ax.plot(q[:, 0], q[:, 1], color="k", lw=1.8)
    ax.set_aspect("equal"); ax.axis("off")
    ax.set_title(f"Baked 2D plan - hidden-line top view ({sum(map(len, inner + outline))} pts)", fontsize=10)
    for a in axs.flat[:3]: a.axis("off")
    m = rep["modes"]
    fig.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=COL[k]) for k in ("prism", "box", "mesh")],
               labels=[f"profile prism ({m['prism']})", f"box ({m['box']})", f"reduced mesh ({m['mesh']})"],
               loc="lower center", ncol=3, fontsize=11, frameon=False)
    plt.tight_layout(rect=(0, 0.03, 1, 1)); plt.savefig(out + "/preview.png", dpi=90)
    print("ok")
