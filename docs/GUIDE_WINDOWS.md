# Object Creator on Windows (step by step)

Turn a 3D file into an Archicad object. Works on Windows 10/11 (64-bit). No Python needed.

## What you need
1. Archicad 30 (installed on this PC).
2. The Tapir add-on for Archicad 30: <https://github.com/ENZYME-APD/tapir-archicad-automation> (needed for *Send to Archicad*).

## Install (once)
1. Open the Releases page of this repository and download `ObjectCreator-windows-x64.zip`.
2. Right-click the zip > **Extract All...** to a folder such as `C:\Tools\ObjectCreator`.
3. Open the folder and double-click **ObjectCreator.exe**. Keep the `_internal` folder next to it; do not move the exe alone.
4. If Windows SmartScreen says "Windows protected your PC": click **More info**, then **Run anyway**.

## Daily use
1. Start Archicad 30 and open your project.
2. Double-click **ObjectCreator.exe**. The chip at the top should say "Archicad: connected".
3. Click **Open...** and pick your 3D file (OBJ, FBX, GLB/glTF, 3DM, IFC, STL, DAE...).
4. Check the size. The *Detected* line shows the guessed unit. If the object looks huge or tiny, change **Unit**.
5. Pick the **Detail level** (Medium is a good start).
6. Set the **plan quality** under *More options* (Full = best 2D symbol).
7. Type the **Archicad name** (the name in the library).
8. Click **Build GSM**. Read the NOTES box for warnings.
9. Click **Send to Archicad**. The object is now in your project's library.
10. In Archicad choose the **Object tool**, find the name in the library list and click in the plan to place it.

## Where things are
- Built files: `%USERPROFILE%\ObjectCreator_out` (or the folder shown in the window).
- Self-test log: `selftest.log` next to the exe (only when you run `ObjectCreator.exe --selftest`).

## Troubleshooting
- **"Archicad: not connected":** is Tapir installed, and Archicad open with a project? Click the status chip to rescan.
- **Build GSM cannot find the converter:** Archicad 30 must be installed. Otherwise set the environment variable `OC_LPXML` to the full path of `LP_XMLConverter.exe`.
- **The exe will not start or a DLL is missing:** the exe was moved out of its folder. Keep `_internal` beside it.
- **File too big / warning about the scene:** very dense models are decimated to fit 2 MB; remove parts you do not need or raise the tolerance.
- **Textures look white:** embedded textures are supported; check the unit first, then the material list in the window.

## Other options (advanced)
- Run from the Archicad Tapir palette with `tapir/ObjectCreator_Tapir.py` (needs Python 3.12), or from source: see the README.
