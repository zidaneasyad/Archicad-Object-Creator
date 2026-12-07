"""Save to folder, zip download (docs/V2_API.md section 10). Nothing is built straight into the user's folder."""
from __future__ import annotations
import shutil
import tempfile
import zipfile
from pathlib import Path

from objcreator import archicad
from .errors import ApiError


def build_files(rec, include_xml: bool = False) -> list[Path]:
    """The .gsm plus its textures (+ xml). All sit in the build folder; textures must be next to the .gsm."""
    r = rec.result
    out = [Path(r.gsm_path)]
    seen = {out[0].name.lower()}
    for t in r.textures:
        p = Path(t.path)
        cand = rec.out_dir / Path(t.name or p.name).name
        src = cand if cand.is_file() else p
        if src.is_file() and src.name.lower() not in seen:
            seen.add(src.name.lower())
            out.append(src)
    if include_xml and Path(r.xml_path).is_file():
        out.append(Path(r.xml_path))
    return out


def file_names(rec) -> list[str]:
    return [p.name for p in build_files(rec, include_xml=True)]


def save(rec, folder: str, overwrite: bool = False, include_xml: bool = False) -> dict:
    dest = Path(folder).expanduser()
    files = build_files(rec, include_xml)
    gsm = files[0]
    existing = [p.name for p in dest.iterdir()] if dest.is_dir() else []
    clash = [n for n in (f.name for f in files[:1]) if n.lower() in {e.lower() for e in existing}]
    if clash and not overwrite:
        sugg = archicad.next_version_name(Path(gsm).stem, existing)
        raise ApiError(409, "exists", f"{clash[0]} already exists in {dest}",
                       {"existing": clash, "suggested_name": sugg})
    dest.mkdir(parents=True, exist_ok=True)
    written, over = [], []
    for f in files:
        target = dest / f.name
        if target.exists():
            over.append(f.name)
        shutil.copy2(f, target)
        written.append(f.name)
    return {"folder": str(dest), "files": written, "overwritten": over}


def zip_to_tempfile(rec, include_xml: bool = False):
    """-> (SpooledTemporaryFile positioned at 0, size). Layout: <Name>/<Name>.gsm + textures (+ .xml)."""
    files = build_files(rec, include_xml)
    stem = Path(files[0]).stem
    tmp = tempfile.SpooledTemporaryFile(max_size=32 << 20)
    with zipfile.ZipFile(tmp, "w") as z:
        for f in files:
            comp = zipfile.ZIP_DEFLATED if f.suffix.lower() == ".xml" else zipfile.ZIP_STORED
            z.write(f, f"{stem}/{f.name}", compress_type=comp)
    size = tmp.tell()
    tmp.seek(0)
    return tmp, size
