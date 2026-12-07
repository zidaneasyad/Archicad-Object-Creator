#!/usr/bin/env python3
"""
Object Creator v2 - launcher for the Tapir palette in Archicad 30 (macOS and Windows).

Put this file in your Tapir scripts folder and run it from the Tapir palette.

First run  : creates a private Python environment, downloads Object Creator from GitHub and
             installs its libraries (~5-10 min, needs internet). Progress is logged.
Later runs : starts the local Object Creator server and opens it in your default browser in a few
             seconds (if it is already running, the same browser tab is reused). The app finds the
             running Archicad through Tapir, so "Send to Archicad" adds the object to THIS project's library.

Requirements: Python 3.12 (python.org installer or Homebrew) - the same Python that
Tapir uses to run scripts. macOS 14+ on Apple Silicon or Intel; Windows 10/11 x64.
Only the Python standard library is used here.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

REPO = "zidaneasyad/Archicad-Object-Creator"
BRANCH = os.environ.get("OC_REF", "v2")  # TODO: back to "main" when v2 merges   # branch or commit to install; override with OC_REF
APP_NAME = "ObjectCreator"
SUPPORTED_PY = ((3, 12),)   # assimp-py ships wheels for 3.12+ only


# ---------------------------------------------------------------- paths
def home_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path.home() / ".local" / "share"
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


HOME = home_dir()
SRC = HOME / "app"                 # downloaded source
VENV = HOME / "venv"
STATE = HOME / "state.json"
LOG = HOME / "launcher.log"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)                      # shows in the Tapir palette output
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def alert(title: str, msg: str) -> None:
    """Native dialog so errors are visible even if the Tapir output is hidden."""
    log(f"{title}: {msg}")
    try:
        if sys.platform == "darwin":
            m = msg.replace('"', "'")
            subprocess.run(["osascript", "-e",
                            f'display dialog "{m}" with title "{title}" buttons {{"OK"}} default button 1'],
                           check=False, timeout=600)
        elif os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, title, 0x40)
    except Exception:
        pass


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


# ---------------------------------------------------------------- python choice
def pick_python() -> str:
    """Python used to create the venv: this one if supported, else look for 3.12 / 3.11."""
    if sys.version_info[:2] in SUPPORTED_PY:
        return sys.executable
    for name in ("python3.12",):
        p = shutil.which(name)
        if p:
            return p
    for p in ("/opt/homebrew/bin/python3.12", "/usr/local/bin/python3.12",
              "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"):
        if Path(p).exists():
            return p
    if os.name == "nt":                                   # Windows: py launcher, python.org and uv installs
        try:
            out = subprocess.run(["py", "-3.12", "-c", "import sys; print(sys.executable)"],
                                 capture_output=True, text=True, timeout=30)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except Exception:
            pass
        cands = [Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python312" / "python.exe"]
        cands += sorted((Path(os.environ.get("APPDATA", "")) / "uv" / "python").glob("cpython-3.12*/python.exe"))
        for c in cands:
            if c.is_file():
                return str(c)
    raise RuntimeError(
        f"Object Creator needs Python 3.12 (found {platform.python_version()}).\n"
        "Install Python 3.12 from python.org, then run this script again.")


# ---------------------------------------------------------------- download / update
def latest_commit() -> str | None:
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}",
                                     headers={"User-Agent": "ObjectCreator-launcher",
                                              "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)["sha"]
    except Exception as e:
        log(f"update check skipped ({e})")
        return None


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, indent=2), encoding="utf-8")


def download_source(sha: str) -> None:
    url = f"https://codeload.github.com/{REPO}/zip/{sha}"
    log(f"downloading Object Creator ({sha[:7]}) ...")
    with tempfile.TemporaryDirectory() as td:
        z = Path(td) / "src.zip"
        req = urllib.request.Request(url, headers={"User-Agent": "ObjectCreator-launcher"})
        with urllib.request.urlopen(req, timeout=120) as r, z.open("wb") as f:
            shutil.copyfileobj(r, f)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(td)
        top = next(p for p in Path(td).iterdir() if p.is_dir())
        if SRC.exists():
            shutil.rmtree(SRC)
        shutil.move(str(top), str(SRC))
    log(f"source ready in {SRC}")


# ---------------------------------------------------------------- environment
def ensure_venv(py: str) -> None:
    if venv_python().exists():
        return
    log(f"creating Python environment with {py} ...")
    subprocess.run([py, "-m", "venv", str(VENV)], check=True)


def install_requirements(force: bool) -> None:
    req = SRC / "requirements.txt"
    stamp = HOME / "requirements.installed"
    if not force and stamp.exists() and stamp.read_text(encoding="utf-8") == req.read_text(encoding="utf-8"):
        return
    log("installing libraries (first run takes several minutes) ...")
    vp = str(venv_python())
    subprocess.run([vp, "-m", "pip", "install", "--upgrade", "pip"], check=True)
    subprocess.run([vp, "-m", "pip", "install", "--only-binary", ":all:", "-r", str(req)], check=True)
    stamp.write_text(req.read_text(encoding="utf-8"), encoding="utf-8")
    log("libraries installed")


# ---------------------------------------------------------------- tapir port
def tapir_port(argv: list[str]) -> str | None:
    """Tapir may pass the Archicad port; accept --port N, port=N or a bare number."""
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--port=") or a.startswith("port="):
            return a.split("=", 1)[1]
        if a.isdigit() and 19723 <= int(a) <= 19743:
            return a
    return None


# ---------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    log(f"Object Creator launcher - {platform.system()} {platform.machine()}, Python {platform.python_version()}")
    try:
        st = load_state()
        sha = latest_commit()
        fresh = not (SRC / "objcreator").exists()
        if fresh or (sha and sha != st.get("sha")):
            if not sha:
                raise RuntimeError("Cannot reach GitHub to download Object Creator. Check the internet connection.")
            if fresh:
                alert("Object Creator", "First run: downloading and installing Object Creator.\n"
                                        "This takes about 5-10 minutes. Archicad stays usable; "
                                        "your browser opens when it is done.")
            download_source(sha)
            st["sha"] = sha
            save_state(st)
        ensure_venv(pick_python())
        install_requirements(force=False)

        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        port = tapir_port(argv)
        if port:
            env["OC_AC_PORT"] = port            # ArchicadLink scans 19723-19743 anyway
        log("starting Object Creator (it opens in your browser) ...")
        kw = {"start_new_session": True} if os.name != "nt" else \
             {"creationflags": 0x00000008 | 0x00000200}   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        subprocess.Popen([str(venv_python()), "-m", "objcreator"], cwd=str(SRC), env=env,
                         stdout=open(HOME / "app.log", "a"), stderr=subprocess.STDOUT, **kw)
        log("Object Creator is running: look for the new browser tab (this palette run can be closed). "
            "The server stops by itself after about 10 minutes without a browser tab.")
        return 0
    except subprocess.CalledProcessError as e:
        alert("Object Creator - install failed",
              f"A setup step failed ({e}).\nDetails in:\n{LOG}")
        return 1
    except Exception as e:
        alert("Object Creator", f"{e}\n\nLog: {LOG}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
