@echo off
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem Nodecraft — Windows 1-Click Installer
rem Installs Python 3.14+ venv, Nodecraft package, install.json pointer, and
rem DaVinci Resolve `Workspace > Scripts > Nodecraft` Utility launcher shim.
rem ============================================================================

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

for %%I in ("%~dp0..") do set "REPO_ROOT=%%~fI"
set "VENV_DIR=%REPO_ROOT%\.venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYTHONW=%VENV_DIR%\Scripts\pythonw.exe"
set "VENV_CLI=%VENV_DIR%\Scripts\nodecraft.exe"

if defined NODECRAFT_CONFIG_DIR (
    set "CONFIG_DIR=%NODECRAFT_CONFIG_DIR%"
) else (
    set "CONFIG_DIR=%APPDATA%\Nodecraft"
)

if defined NODECRAFT_RESOLVE_SCRIPTS_DIR (
    set "RESOLVE_SCRIPTS_DIR=%NODECRAFT_RESOLVE_SCRIPTS_DIR%"
) else (
    set "RESOLVE_SCRIPTS_DIR=%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility"
)

set "SYSTEM_RESOLVE_SCRIPTS_DIR=%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Fusion\Scripts\Utility"

echo.
echo ========================================================================
echo  Nodecraft Installer (Windows)
echo  100%% Native DaVinci Resolve Studio Color Page Nodes
echo ========================================================================
echo.
echo Repository : %REPO_ROOT%
echo Config dir : %CONFIG_DIR%
echo.

rem ----------------------------------------------------------------------------
rem 1. Pre-flight check: Official CPython 3.14+ with stdlib compression.zstd
rem ----------------------------------------------------------------------------
echo [1/5] Checking Python 3.14+ runtime...
set "PY_CMD="
set "PY_ARGS="

call :probe_python "py" "-3.14"
if not defined PY_CMD call :probe_python "python" ""
if not defined PY_CMD call :probe_python "python3" ""
if not defined PY_CMD call :probe_python "py" "-3"

if not defined PY_CMD (
    echo.
    echo [ERROR] Compatible Python 3.14+ runtime not found.
    echo.
    echo Nodecraft requires official 64-bit Python 3.14 or newer from:
    echo   https://www.python.org/downloads/
    echo.
    echo Why Python 3.14+:
    echo   - Uses Python 3.14 stdlib compression.zstd for lossless .drx node graphs.
    echo   - Verified ABI compatibility with DaVinci Resolve Studio fusionscript.dll.
    echo   - Avoid standalone Python 3.12 builds, which can crash fusionscript.dll.
    echo.
    goto :fail
)

for /f "usebackq delims=" %%V in (`%PY_CMD% %PY_ARGS% -c "import sys; print(sys.version.split()[0] + ' (' + sys.executable + ')')"`) do (
    echo   Found Python %%V
)

rem ----------------------------------------------------------------------------
rem 2. Create or validate virtual environment (.venv)
rem ----------------------------------------------------------------------------
echo.
echo [2/5] Preparing virtual environment (.venv)...
if exist "%VENV_PYTHON%" (
    "%VENV_PYTHON%" -c "import sys, compression.zstd; assert sys.version_info >= (3, 14)" >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Existing .venv uses Python older than 3.14 or lacks compression.zstd.
        echo         Please delete "%VENV_DIR%" and re-run installer\install.bat.
        goto :fail
    )
    echo   Reusing verified Python 3.14+ virtual environment.
) else (
    echo   Creating virtual environment at "%VENV_DIR%"...
    %PY_CMD% %PY_ARGS% -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment at "%VENV_DIR%".
        goto :fail
    )
)

rem ----------------------------------------------------------------------------
rem 3. Install dependencies and Nodecraft package
rem ----------------------------------------------------------------------------
echo.
echo [3/5] Installing dependencies and Nodecraft package...
"%VENV_PYTHON%" -m pip install --upgrade-strategy only-if-needed -r "%REPO_ROOT%\requirements.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install Python dependencies from requirements.txt.
    goto :fail
)

"%VENV_PYTHON%" -m pip install --no-deps -e "%REPO_ROOT%"
if errorlevel 1 (
    echo [ERROR] Failed to install Nodecraft editable package.
    goto :fail
)

rem ----------------------------------------------------------------------------
rem 4. Write install.json & install DaVinci Resolve Utility Script shim
rem ----------------------------------------------------------------------------
echo.
echo [4/5] Registering Resolve launcher shim and install metadata...
if not exist "%CONFIG_DIR%" mkdir "%CONFIG_DIR%"
if errorlevel 1 (
    echo [ERROR] Could not create config directory "%CONFIG_DIR%".
    goto :fail
)

"%VENV_PYTHON%" -c "import datetime, json, pathlib, sys; import nodecraft; cfg_dir, repo, venv, py, pyw = sys.argv[1:6]; data = {'schema_version': '1.0', 'version': nodecraft.__version__, 'repo_root': repo, 'venv_dir': venv, 'python': py, 'pythonw': pyw, 'installed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}; target = pathlib.Path(cfg_dir) / 'install.json'; tmp = target.with_suffix('.json.tmp'); tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8'); tmp.replace(target); print('  Wrote', target)" "%CONFIG_DIR%" "%REPO_ROOT%" "%VENV_DIR%" "%VENV_PYTHON%" "%VENV_PYTHONW%"
if errorlevel 1 (
    echo [ERROR] Failed to write install.json.
    goto :fail
)

if not exist "%RESOLVE_SCRIPTS_DIR%" mkdir "%RESOLVE_SCRIPTS_DIR%"
if errorlevel 1 (
    echo [ERROR] Could not create Resolve Utility Scripts folder: "%RESOLVE_SCRIPTS_DIR%"
    goto :fail
)

copy /y "%REPO_ROOT%\installer\Nodecraft.py" "%RESOLVE_SCRIPTS_DIR%\Nodecraft.py" >nul
if errorlevel 1 (
    echo [ERROR] Failed to copy Nodecraft.py into "%RESOLVE_SCRIPTS_DIR%".
    goto :fail
)
echo   Installed Resolve script : %RESOLVE_SCRIPTS_DIR%\Nodecraft.py
echo   (Optional all-users path : %SYSTEM_RESOLVE_SCRIPTS_DIR%\Nodecraft.py -- requires Administrator)

rem ----------------------------------------------------------------------------
rem 5. Post-install self-check
rem ----------------------------------------------------------------------------
echo.
echo [5/5] Running post-install self-check...
"%VENV_PYTHON%" -c "import compression.zstd, numpy, PIL, PySide6, nodecraft; print('  Verified imports OK -- Nodecraft v' + nodecraft.__version__)"
if errorlevel 1 (
    echo [ERROR] Import self-check failed.
    goto :fail
)

"%VENV_PYTHON%" -m nodecraft --help >nul
if errorlevel 1 (
    echo [ERROR] `python -m nodecraft --help` self-check failed.
    goto :fail
)

if exist "%VENV_CLI%" (
    "%VENV_CLI%" --help >nul
    if errorlevel 1 (
        echo [ERROR] `nodecraft.exe --help` self-check failed.
        goto :fail
    )
)

echo.
echo ========================================================================
echo  Nodecraft installation complete.
echo ========================================================================
echo.
echo Next steps inside DaVinci Resolve Studio (20.3+):
echo   1. Enable: Preferences ^> System ^> General ^> External scripting using ^> Local
echo   2. Restart DaVinci Resolve Studio if it was already open.
echo   3. Open the Color Page and keep the Gallery panel open.
echo   4. Launch from: Workspace ^> Scripts ^> Nodecraft
echo      (or run directly: "%VENV_CLI%")
echo.
goto :done

:probe_python
set "_CAND=%~1"
set "_ARG=%~2"
if "%_ARG%"=="" (
    %_CAND% -c "import sys, compression.zstd; assert sys.version_info >= (3, 14)" >nul 2>&1
) else (
    %_CAND% %_ARG% -c "import sys, compression.zstd; assert sys.version_info >= (3, 14)" >nul 2>&1
)
if not errorlevel 1 (
    set "PY_CMD=%_CAND%"
    set "PY_ARGS=%_ARG%"
)
exit /b 0

:fail
echo Installation aborted. See the error message above.
if "%NO_PAUSE%"=="0" (
    echo %CMDCMDLINE% | find /i "/c" >nul && pause
)
exit /b 1

:done
if "%NO_PAUSE%"=="0" (
    echo %CMDCMDLINE% | find /i "/c" >nul && pause
)
exit /b 0
