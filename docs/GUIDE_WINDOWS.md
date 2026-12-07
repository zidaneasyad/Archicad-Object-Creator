# Object Creator on Windows (step by step)

Turn almost any 3D file into an Archicad object (`.gsm`). Works on Windows 10 and 11 (64-bit).
Object Creator runs on your PC and opens in your web browser. Nothing is uploaded anywhere.

Mac colleagues: see the [Mac guide](GUIDE_MAC.md). It has the same sections in the same order.

**What you need**
- **Archicad 30 installed** on this PC. Object Creator uses its converter (`LP_XMLConverter.exe`) to make the `.gsm` file. Archicad does **not** have to be running just to save a `.gsm`.
- For **Send to Archicad** only: Archicad 30 running with a project open, and the free
  [Tapir add-on](https://github.com/ENZYME-APD/tapir-archicad-automation).
- Internet for the first install (a few hundred MB).
- **Python 3.12** only for option A (Tapir palette script). Options B and C need no Python install and no administrator rights.

## Install

Pick one. **A (Tapir palette script) is recommended** if you use Tapir. **B** is a ready-made app to download if you do not want to install Python.

### A. Archicad Tapir palette script (recommended)
Start Object Creator from inside Archicad with one click. It installs itself the first time and updates itself after that.
1. Install **Python 3.12** from <https://www.python.org/downloads/> and the Tapir add-on for Archicad 30. Restart Archicad.
2. Download `tapir/ObjectCreator_Tapir.py` from this repository and copy it into Tapir's scripts folder. If Tapir asks which Python to use, choose Python 3.12.
3. In Archicad click **ObjectCreator_Tapir** in the Tapir palette. The first run takes 5-10 minutes (a dialog tells you). After that, your browser opens Object Creator in a few seconds and the script updates the app by itself.

### B. Downloadable app (.exe), no Python needed
1. Open the [Releases](../../../releases) page and download `ObjectCreator-windows-x64.zip`.
2. Right-click the zip > **Extract All...** to a folder such as `C:\Tools\ObjectCreator`.
3. Open the folder and double-click **ObjectCreator.exe**. Keep the `_internal` folder next to it; do not move the exe alone.

### C. One-click installer
1. Download `ObjectCreator-Windows.bat` from the [install folder of this repository](../install/) (open the file, click the download button).
2. Double-click it in your **Downloads** folder. If Windows warns you, see *First open* below.
3. A black window opens and shows the steps. It installs a small helper called *uv*, a private Python 3.12 and the libraries, then adds **Object Creator** to the Start menu and the desktop. The first time takes about 5-10 minutes. It changes nothing else on your PC.
4. When it says **Done**, press any key. Start **Object Creator** from the Start menu or the desktop icon.

## First open

Windows warns about programs it does not know. Object Creator is safe, but it is not signed with a paid certificate, so you confirm once:
1. In the blue window "Windows protected your PC" click **More info**.
2. Click **Run anyway**.
3. If the file is blocked completely: right-click it > **Properties**, tick **Unblock** at the bottom, click **OK**, and open it again.

The Start-menu and desktop shortcuts made by option C open with a normal double-click, no warning.

## Using the app

![Object Creator in the browser: original and result side by side](img/v2/spinner-asis-3d.png)

1. Open **Object Creator**. Your browser shows the app with an empty drop area. The moon button at the top right switches to dark mode.

   | Light | Dark |
   |---|---|
   | ![empty light](img/v2/app-empty-light.png) | ![empty dark](img/v2/app-empty-dark.png) |

   At the top, the status chip says whether Archicad is connected.
2. Click **Open...** (or drag your file into the page) and pick your 3D file: OBJ, FBX, GLB/glTF, 3DM, IFC, STL, DAE and more.
3. Check the size. The *Detected* line shows the guessed unit. If the object looks huge or tiny, change **Unit**.
4. Choose what you want to do:
   - **Convert as-is**: a faithful copy. The 3D mesh is never simplified and textures keep their full resolution (switch off **Keep full-resolution textures** to make them smaller). For very large scans the 2D plan is made from a lighter copy; the 3D stays complete. If the model is too big for one Archicad object (roughly over 100 MB), the app warns you and offers a lossless clean or **Optimise** instead.
   - **Optimise**: makes the object lighter with three detail levels (Detailed, Medium, Simple), within the **Size limit (MB)** you set (default 2 MB; tick **No limit** to turn it off). Best for objects you will place many times. The deviation view shows where the simplified version differs from the original.
   - **Lossless clean** (both modes): after loading, if your file carries junk (duplicate faces, hidden parts inside other parts, duplicate materials, image metadata), the app asks *"You can shrink this object from X MB to Y MB without losing any detail. Proceed?"*. **Yes, clean it** removes only what cannot be seen; **No, keep everything** leaves the file untouched. You can also switch **Lossless clean** on or off in the settings.
5. Look at the three views to check the result: 3D, the 2D floor-plan symbol and the materials.
   The 2D symbol has **no fill** by default (outline and inner lines only). To get a fill, place the object in Archicad, open the object's settings and switch on **Show Fill** under *2D Representation*.

   | Optimise (LOD) | 2D floor-plan symbol |
   |---|---|
   | ![optimise](img/v2/spinner-optimise-3d.png) | ![plan](img/v2/spinner-plan.png) |


6. Type the **Archicad name** (the name the object gets in the library).
7. Click **Save .gsm...**. The file is written to the folder shown (default `%USERPROFILE%\ObjectCreator_out`). You can also download it as a zip. **This always works, even without Archicad or Tapir.**
8. **Send to Archicad** appears active when the chip says *connected* (Archicad 30 open with a project, Tapir installed). It adds the object, with textures, to that project's library but does not place it. If the button is grey, hover it to read why.
   If an object with the same name is already in the project's library, the app asks: **Overwrite** (replace it) or **Rename** (for example `name_v2`), or **Cancel**.
9. In Archicad choose the **Object tool**, find the name in the library list and click in the plan to place it.

| In Archicad: as-is (textures kept) | Optimise (left) vs as-is (right) |
|---|---|
| ![as-is in Archicad](img/v2/spinner-archicad-asis.png) | ![compare](img/v2/spinner-archicad-compare.png) |

**Resize in Archicad:** select the object and change Width/Depth/Height in its settings, or drag its stretch hotspots. Objects made before v2.0.2 cannot be resized; convert them again.

![Object settings in Archicad](img/v2/spinner-archicad-settings.png)

*Test object: "K's Blade Runner Spinner" by Lor.Hang.Chuan on Sketchfab, CC BY 4.0.*

To convert another file, click **Clear** (next to the file name) and drop the next file. When you are done, just close the browser tab. The program stops by itself after about 10 minutes.

## Update
- **Option C:** double-click `ObjectCreator-Windows.bat` again. It keeps your Python and only updates the app and the libraries, and takes a minute or two.
- **Option B:** download the new zip from Releases and replace the folder.
- **Option A:** nothing to do, the script updates itself when a new version is published.
- A specific version can be installed by running the installer from a Command Prompt with the version name, for example `ObjectCreator-Windows.bat v2.0.0`.

## Uninstall
1. Delete the **Object Creator** shortcuts from the Start menu (right-click > Uninstall/Delete) and from the desktop. (Option B: delete the folder you extracted.)
2. Delete the folder `%LOCALAPPDATA%\ObjectCreator` (paste it into the Explorer address bar). It holds the private Python, the libraries and the app. (Option A keeps its files in the same folder.)
3. Optional: delete `%USERPROFILE%\.objcreator` (settings and logs).
4. Your objects in `%USERPROFILE%\ObjectCreator_out` and in Archicad stay. Delete them yourself if you want.

## Troubleshooting
- **Windows says "Windows protected your PC":** see *First open*.
- **The installer stops with an error:** check the internet connection and run it again. It continues where it stopped. A company firewall can block the downloads; try another network.
- **The shortcut does nothing:** double-click `%LOCALAPPDATA%\ObjectCreator\run-with-log.bat`. It shows the program's messages in a black window; the address of the app is printed there and you can paste it into your browser.
- **Status chip says "Archicad: not connected":** is Archicad 30 running with a project open, and Tapir installed? Click the chip to rescan. You can still **Save .gsm...**.
- **Save .gsm cannot find the converter:** Archicad 30 must be installed on this PC (running is not needed). If it is in an unusual place, set the environment variable `OC_LPXML` to the full path of `LP_XMLConverter.exe`.
- **Option B: the exe will not start or a DLL is missing:** the exe was moved out of its folder. Keep `_internal` beside it.
- **Object is huge or tiny:** change **Unit** (and check **Up axis**).
- **"Too big for one Archicad object" (Convert as-is):** Archicad cannot compile a single object of that size. Accept the lossless clean if offered, or click **Switch to Optimise** (raise the **Size limit** if you want more detail).
- **Optimise result looks too simple:** raise the **Size limit (MB)** or tick **No limit**.
- **Large scans (100-300 MB) load slowly:** this is normal; the first load can take a few minutes and needs free memory (about 3-4x the file size). Close other heavy programs, wait for the progress bar, and use **Optimise** rather than **Convert as-is** so the object stays small enough for Archicad.
- **The 2D symbol has no fill:** this is the default. See step 5 of *Using the app*.
- **Textures look white:** check the unit first, then the materials list.
- **Tapir script stops at start:** install Python 3.12 from python.org and run it again. Python 3.11 is not enough.
- Still stuck: attach `%USERPROFILE%\.objcreator\server.log` to an issue on GitHub.
