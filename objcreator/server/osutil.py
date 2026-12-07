"""Local OS helpers: prefs, single-instance file, folder picker, reveal (docs/V2_API.md sections 2.2, 6.1, 6.9)."""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

from .errors import ApiError

DEFAULT_PREFS = {"save_folder": str(Path.home() / "ObjectCreator_out"), "theme": "system", "last_mode": "optimise"}


def home_dir() -> Path:
    d = Path(os.environ.get("OC_HOME") or Path.home() / ".objcreator")
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- prefs
def load_prefs(home: Path) -> dict:
    p = dict(DEFAULT_PREFS)
    try:
        p.update({k: v for k, v in json.loads((home / "prefs.json").read_text("utf-8")).items() if k in DEFAULT_PREFS})
    except (OSError, ValueError):
        pass
    return p


def save_prefs(home: Path, patch: dict) -> dict:
    p = load_prefs(home)
    for k, v in patch.items():
        if k in DEFAULT_PREFS:
            if not isinstance(v, str):
                raise ApiError(400, "bad_request", f"{k}: expected string")
            p[k] = v
    (home / "prefs.json").write_text(json.dumps(p, indent=1), "utf-8")
    return p


# ---- single instance
def write_instance(home: Path, info: dict):
    f = home / "server.json"
    f.write_text(json.dumps(info), "utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass


def read_instance(home: Path) -> dict | None:
    try:
        return json.loads((home / "server.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None


def remove_instance(home: Path, pid: int):
    cur = read_instance(home)
    if cur and cur.get("pid") == pid:
        try:
            (home / "server.json").unlink()
        except OSError:
            pass


# ---- folder picker / reveal
def pick_folder(start: str | None = None) -> str | None:
    """Native folder dialog. -> path, None when cancelled. Raises ApiError 501 where not supported."""
    env = None
    if sys.platform.startswith("win"):
        # start folder goes in via an env var, never into the script text: PowerShell also treats the typographic
        # quotes U+2018..U+201B as string delimiters, so quoting it inline is injectable
        ps = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; "
              "if ($env:OC_PICK_START) { $d.SelectedPath = $env:OC_PICK_START }; "
              "if ($d.ShowDialog() -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }")
        cmd = ["powershell", "-NoProfile", "-STA", "-Command", ps]
        env = {k: v for k, v in os.environ.items() if k != "OC_PICK_START"}
        if isinstance(start, str) and start.strip():
            env["OC_PICK_START"] = start
    elif sys.platform == "darwin":
        cmd = ["osascript", "-e", "POSIX path of (choose folder)"]
    else:
        raise ApiError(501, "not_supported", "folder picker not available on this OS")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ApiError(501, "not_supported", f"folder picker failed: {e}") from None
    out = r.stdout.strip()
    return out or None


def reveal(path: str):
    p = Path(path)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(p if p.is_dir() else p.parent))        # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)] if p.is_file() else ["open", str(p)])
        else:
            raise ApiError(501, "not_supported", "reveal not available on this OS")
    except OSError as e:
        raise ApiError(400, "bad_path", str(e)) from None
