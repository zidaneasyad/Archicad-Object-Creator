@echo off
rem ============================================================================
rem Object Creator - one-click installer / updater for Windows (no admin, no Python needed).
rem Double-click to install. Run again any time to update.
rem
rem   ObjectCreator-Windows.bat [ref] [--dry-run]
rem     ref        GitHub branch or tag to install (default: v2 until v2 merges into main). Example: v2.0.0
rem     --dry-run  print what would happen, change nothing
rem
rem Optional environment variables (mostly for testing):
rem   OC_INSTALL_HOME   install folder (default %LOCALAPPDATA%\ObjectCreator)
rem   OC_REF            same as the ref argument
rem   OC_SOURCE_DIR     copy the app from this local folder instead of downloading from GitHub
rem   OC_NO_SHORTCUTS   set to 1 to skip Start-menu and desktop shortcuts
rem   OC_NO_PAUSE       set to 1 to not wait for a key press at the end
rem ============================================================================
setlocal EnableExtensions
set "REPO=zidaneasyad/Archicad-Object-Creator"
set "REF=v2"
if defined OC_REF set "REF=%OC_REF%"
set "DRY=0"

:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--dry-run" goto p_dry
set "REF=%~1"
shift
goto parse
:p_dry
set "DRY=1"
shift
goto parse
:parsed

set "OCHOME=%LOCALAPPDATA%\ObjectCreator"
if defined OC_INSTALL_HOME set "OCHOME=%OC_INSTALL_HOME%"
set "UVDIR=%OCHOME%\uv"
set "UV=%UVDIR%\uv.exe"
set "ENVDIR=%OCHOME%\env"
set "APPDIR=%OCHOME%\app"
set "PYW=%ENVDIR%\Scripts\pythonw.exe"
set "PYX=%ENVDIR%\Scripts\python.exe"
set "TMPDIR=%OCHOME%\tmp"

rem keep everything uv does inside the install folder: no PATH change, easy uninstall
set "UV_INSTALL_DIR=%UVDIR%"
set "UV_NO_MODIFY_PATH=1"
set "UV_PYTHON_INSTALL_DIR=%OCHOME%\python"
set "UV_CACHE_DIR=%OCHOME%\cache"

echo.
echo  Object Creator installer
echo  ------------------------
echo  Install folder : %OCHOME%
echo  Version (ref)  : %REF%
if "%DRY%"=="1" echo  DRY RUN: nothing will be changed.
echo.

if "%DRY%"=="1" goto dry

rem ---- 1. uv (standalone, user folder, no admin)
if not exist "%OCHOME%" mkdir "%OCHOME%"
if exist "%UV%" goto uv_ok
echo [1/5] Installing uv (small helper that fetches Python) ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
if errorlevel 1 goto fail
if not exist "%UV%" goto fail
goto uv_done
:uv_ok
echo [1/5] uv already installed.
:uv_done

rem ---- 2. app source
echo [2/5] Getting Object Creator (%REF%) ...
if exist "%TMPDIR%" rmdir /s /q "%TMPDIR%"
mkdir "%TMPDIR%"
if defined OC_SOURCE_DIR goto src_local
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/%REPO%/archive/%REF%.zip' -OutFile '%TMPDIR%\src.zip'; Expand-Archive -Force -LiteralPath '%TMPDIR%\src.zip' -DestinationPath '%TMPDIR%\x'; $d=Get-ChildItem '%TMPDIR%\x' -Directory | Select-Object -First 1; if (Test-Path '%APPDIR%') { Remove-Item -Recurse -Force '%APPDIR%' }; Move-Item -LiteralPath $d.FullName -Destination '%APPDIR%'"
if errorlevel 1 goto fail
goto src_done
:src_local
echo       (local source: %OC_SOURCE_DIR%)
robocopy "%OC_SOURCE_DIR%" "%APPDIR%" /MIR /XD .git .claude __pycache__ test_assets .venv /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto fail
:src_done
rmdir /s /q "%TMPDIR%" 2>nul
if not exist "%APPDIR%\objcreator" goto fail

rem ---- 3. Python 3.12 + environment
echo [3/5] Preparing Python 3.12 environment (downloads Python the first time) ...
if exist "%PYX%" goto env_ok
"%UV%" venv --python 3.12 "%ENVDIR%"
if errorlevel 1 goto fail
:env_ok

rem ---- 4. libraries
echo [4/5] Installing libraries (several minutes the first time) ...
"%UV%" pip install --python "%PYX%" -r "%APPDIR%\requirements.txt"
if errorlevel 1 goto fail

rem ---- 5. launcher
echo [5/5] Creating launcher ...
> "%OCHOME%\run-with-log.bat" echo @echo off
>> "%OCHOME%\run-with-log.bat" echo cd /d "%APPDIR%"
>> "%OCHOME%\run-with-log.bat" echo "%PYX%" -m objcreator %%*
>> "%OCHOME%\run-with-log.bat" echo pause
if "%OC_NO_SHORTCUTS%"=="1" goto lnk_done
set "ICON=%APPDIR%\packaging\icon.ico"
set "SM=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Object Creator.lnk"
set "DT=%USERPROFILE%\Desktop\Object Creator.lnk"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; foreach($p in '%SM%','%DT%'){ $s=$w.CreateShortcut($p); $s.TargetPath='%PYW%'; $s.Arguments='-m objcreator'; $s.WorkingDirectory='%APPDIR%'; $s.Description='Object Creator'; if(Test-Path '%ICON%'){$s.IconLocation='%ICON%'}; $s.Save() }"
if errorlevel 1 goto fail
:lnk_done

echo.
echo  Done. Open "Object Creator" from the Start menu or the desktop icon.
echo  To update later, run this installer again.
echo.
if /i not "%OC_NO_PAUSE%"=="1" pause
exit /b 0

:dry
echo [1/5] Would install uv into        %UVDIR%   (skipped if present)
if defined OC_SOURCE_DIR (echo [2/5] Would copy app from          %OC_SOURCE_DIR%) else (echo [2/5] Would download app from       https://github.com/%REPO%/archive/%REF%.zip)
echo       and place it in              %APPDIR%
echo [3/5] Would create Python 3.12 env  %ENVDIR%
echo [4/5] Would pip-install             %APPDIR%\requirements.txt  (via uv)
if "%OC_NO_SHORTCUTS%"=="1" (echo [5/5] Would skip shortcuts) else (echo [5/5] Would create shortcuts       Start menu + Desktop "Object Creator")
echo.
if /i not "%OC_NO_PAUSE%"=="1" pause
exit /b 0

:fail
echo.
echo  Something went wrong (see the messages above).
echo  Check your internet connection and run this installer again.
echo  Install folder: %OCHOME%
echo.
if /i not "%OC_NO_PAUSE%"=="1" pause
exit /b 1
