# Object Creator on Mac (step by step)

Turn a 3D file into an Archicad object, from inside Archicad. Works on macOS 14 or newer, Apple Silicon and Intel.

## What you need
1. Archicad 30.
2. The Tapir add-on for Archicad 30: <https://github.com/ENZYME-APD/tapir-archicad-automation>
3. Python 3.12 from <https://www.python.org/downloads/> (the Tapir route needs it).
4. Internet for the first run (about 600 MB download).

## Install (once)
1. Install Python 3.12 (double-click the python.org installer).
2. Install the Tapir add-on in Archicad 30 and restart Archicad.
3. Download `tapir/ObjectCreator_Tapir.py` from this repository.
4. Copy it into Tapir's scripts folder. If Tapir asks which Python to use, choose `python3.12`.
5. Open Archicad, open your project, and click **ObjectCreator_Tapir** in the Tapir palette.
6. **The first run takes 5-10 minutes** (it builds a private Python environment and downloads the libraries). A dialog
   appears if something fails. Wait until the Object Creator window opens.
7. Next runs open in a few seconds and update themselves when a new version is published.

## Daily use
1. Open your project in Archicad, click **ObjectCreator_Tapir** in the Tapir palette.
2. Click **Open...** and pick your 3D file (OBJ, FBX, GLB/glTF, 3DM, IFC, STL, DAE...).
3. Check the size. The *Detected* line shows the guessed unit. If the object looks huge or tiny, change **Unit**.
4. Pick the **Detail level** you want the object to open with (Medium is a good start).
5. Set the **plan quality** under *More options* (Full = best 2D symbol).
6. Type the **Archicad name** (the name in the library).
7. Click **Build GSM**. Read the NOTES box for warnings.
8. Click **Send to Archicad**. The object is now in your project's library.
9. In Archicad choose the **Object tool**, find the name in the library list and click in the plan to place it.

## Where things are
- Program and logs: `~/Library/Application Support/ObjectCreator` (`launcher.log`, `app.log`).
- Built files: `~/ObjectCreator_out` (or the folder shown in the window).

## Troubleshooting
- **"Archicad: not connected":** is Tapir installed, and Archicad open with a project? Click the status chip to rescan.
- **Build GSM cannot find the converter:** Archicad 30 must be installed. Otherwise set `OC_LPXML` to the full path of `LP_XMLConverter`.
- **"App can't be opened" (release app only):** right-click the app > Open, or System Settings > Privacy & Security > Open Anyway.
- **Wrong Python / launcher stops at start:** install Python 3.12 from python.org and run the script again. Python 3.11 is not enough (one required library has no wheel for it).
- **File too big / warning about the scene:** very dense models are decimated to fit 2 MB; remove parts you do not need or raise the tolerance.
- **Textures look white:** embedded textures are supported; check the unit first, then the material list in the window.
- Still stuck: open `launcher.log` and `app.log` and attach them to a GitHub issue.

## Other options (advanced)
- Download the Mac app from Releases (Apple Silicon, ad-hoc signed, untested on real hardware).
- Run from source: see the README.
