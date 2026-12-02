"""Read a .3dm without Rhino: expand (nested) block instances, collect render meshes per object,
resolve each object's material colour. Returns list of (name, trimesh, material_name, rgb)."""
import numpy as np, trimesh, rhino3dm as r

UNIT = {r.UnitSystem.Millimeters: 0.001, r.UnitSystem.Centimeters: 0.01, r.UnitSystem.Meters: 1.0,
        r.UnitSystem.Inches: 0.0254, r.UnitSystem.Feet: 0.3048}


def _xf(t):
    return np.array([[getattr(t, f"M{i}{j}") for j in range(4)] for i in range(4)])


def _mesh_of(g):
    t = type(g).__name__
    parts = []
    if t == "Mesh": parts = [g]
    elif t == "Brep": parts = [g.Faces[i].GetMesh(r.MeshType.Any) for i in range(len(g.Faces))]
    elif t in ("Extrusion", "SubD"): parts = [g.GetMesh(r.MeshType.Any)]
    V, F, off = [], [], 0
    for m in parts:
        if m is None or len(m.Faces) == 0: continue
        m.Faces.ConvertQuadsToTriangles()
        v = np.array([[p.X, p.Y, p.Z] for p in m.Vertices])
        fc = np.array([m.Faces[i][:3] for i in range(len(m.Faces))])
        V.append(v); F.append(fc + off); off += len(v)
    if not V: return None
    return trimesh.Trimesh(np.vstack(V), np.vstack(F), process=False)


def load(path):
    f = r.File3dm.Read(path)
    scale = UNIT.get(f.Settings.ModelUnitSystem, 1.0)
    layers = {l.Index: l for l in f.Layers}
    mats = list(f.Materials)
    objs = {o.Attributes.Id: o for o in f.Objects}
    idefs = {d.Id: d for d in f.InstanceDefinitions}

    def material(o, parent_mat):
        a = o.Attributes
        src = a.MaterialSource
        if src == r.ObjectMaterialSource.MaterialFromObject and 0 <= a.MaterialIndex < len(mats): mi = a.MaterialIndex
        elif src == r.ObjectMaterialSource.MaterialFromParent and parent_mat is not None: return parent_mat
        else: mi = layers[a.LayerIndex].RenderMaterialIndex
        if 0 <= mi < len(mats):
            m = mats[mi]; c = m.DiffuseColor
            return (m.Name or layers[a.LayerIndex].Name, (c[0] / 255, c[1] / 255, c[2] / 255))
        l = layers[a.LayerIndex]; c = l.Color
        return (l.Name, (c[0] / 255, c[1] / 255, c[2] / 255))

    out = []
    def walk(o, X, parent_mat, depth):
        g = o.Geometry; mat = material(o, parent_mat)
        if type(g).__name__ == "InstanceReference":
            d = idefs.get(g.ParentIdefId)
            if d is None or depth > 8: return
            Xn = X @ _xf(g.Xform)
            for oid in d.GetObjectIds():
                if oid in objs: walk(objs[oid], Xn, mat, depth + 1)
            return
        tm = _mesh_of(g)
        if tm is None: return
        tm.apply_transform(X)
        out.append((f"{layers[o.Attributes.LayerIndex].Name}", tm, mat[0], mat[1]))

    S = np.diag([scale, scale, scale, 1.0])
    for o in f.Objects:
        if not o.Attributes.IsInstanceDefinitionObject: walk(o, S, None, 0)
    return out
