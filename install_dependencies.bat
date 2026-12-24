@echo off
setlocal EnableExtensions
title LCSC / EasyEDA Search - Dependency Installer

set "PLUGIN_DIR=%~dp0"
set "VENV_DIR=%LOCALAPPDATA%\KiCad\11.0\python-environments\com.lcsc.kicad.search"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "REQ=%PLUGIN_DIR%requirements.txt"

echo ============================================================
echo   LCSC / EasyEDA Search - Dependency Installer
echo ============================================================
echo.

rem --- 1. Locate KiCad 11 Python ---
set "KICAD_PY="
for %%P in (
    "%ProgramFiles%\KiCad\11.0\bin"
    "%ProgramFiles(x86)%\KiCad\11.0\bin"
    "D:\Program Files\KiCad\11.0\bin"
    "C:\Program Files\KiCad\11.0\bin"
) do (
    if not defined KICAD_PY if exist "%%~P\python.exe" set "KICAD_PY=%%~P\python.exe"
)

if not defined KICAD_PY (
    echo [ERROR] KiCad 11 Python not found.
    echo Please install KiCad 11 first, or set KICAD_PY manually in this script.
    goto :fail
)
echo KiCad Python : %KICAD_PY%
echo Plugin dir   : %PLUGIN_DIR%
echo Target venv  : %VENV_DIR%
echo.

rem --- 2. Create the plugin venv if KiCad has not created it yet ---
if not exist "%VENV_PY%" (
    echo [1/3] Creating plugin Python environment with system site-packages...
    "%KICAD_PY%" -m venv --system-site-packages "%VENV_DIR%"
    if errorlevel 1 goto :fail
) else (
    echo [1/3] Plugin Python environment already exists.
)

rem --- Remove leftovers from interrupted pip installs (~-prefixed dirs) ---
if exist "%VENV_DIR%\Lib\site-packages" (
    for /d %%D in ("%VENV_DIR%\Lib\site-packages\~*") do rd /s /q "%%D" 2>nul
)

if not exist "%REQ%" (
    echo [ERROR] requirements.txt not found: %REQ%
    goto :fail
)

rem --- 3. Install dependencies using domestic PyPI mirrors ---
echo [2/3] Installing dependencies (Tsinghua / Aliyun mirrors)...
"%VENV_PY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%VENV_PY%" -m pip install -r "%REQ%" --timeout 120 --retries 5
if errorlevel 1 (
    echo.
    echo [WARN] First attempt failed. Retrying without cache and with longer timeout...
    "%VENV_PY%" -m pip install -r "%REQ%" --no-cache-dir --timeout 180 --retries 8
    if errorlevel 1 goto :fail
)

rem --- 4. Verify all required modules (KiCad kipy first, bundled fallback) ---
echo.
echo [3/3] Verifying installation...
"%VENV_PY%" -c "import sys; sys.path.insert(0, sys.argv[1]); import lcsc_action; lcsc_action._ensure_kipy_path(); import wx, easyeda2kicad, google.protobuf, pynng, zstandard, kipy; print('OK: wxPython, easyeda2kicad, protobuf, pynng, zstandard, kipy are all available'); print('kipy source:', lcsc_action._kipy_source())" "%PLUGIN_DIR%."
if errorlevel 1 (
    echo [ERROR] Verification failed. Please check the pip output above.
    "%VENV_PY%" "%PLUGIN_DIR%lcsc_action.py" --diagnose
    goto :fail
)

echo.
echo ============================================================
echo   Installation complete. Please restart KiCad 11.
echo ============================================================
pause
exit /b 0

:fail
echo.
echo [FAILED] Dependency installation did not complete.
echo If only kipy failed to import, the KiCad 11 installation may be missing
echo its kipy component. Reinstall/repair KiCad 11, or check that the plugin
echo folder contains kipy_bundled\kipy.
echo You can also run diagnostics:
echo   "%VENV_PY%" "%PLUGIN_DIR%lcsc_action.py" --diagnose
pause
exit /b 1
