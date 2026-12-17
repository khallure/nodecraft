@echo off
setlocal EnableExtensions

rem ============================================================================
rem Nodecraft — Windows Uninstaller
rem Removes the Resolve Utility Script shim and install.json pointer while
rem strictly preserving your saved JSON presets.
rem ============================================================================

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"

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

set "SHIM_PATH=%RESOLVE_SCRIPTS_DIR%\Nodecraft.py"
set "INSTALL_JSON=%CONFIG_DIR%\install.json"
set "LAUNCHER_LOG=%CONFIG_DIR%\launcher.log"
set "PRESETS_DIR=%CONFIG_DIR%\presets"
set "SYSTEM_SHIM_PATH=%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Fusion\Scripts\Utility\Nodecraft.py"

echo.
echo ========================================================================
echo  Nodecraft Uninstaller (Windows)
echo ========================================================================
echo.

if exist "%SHIM_PATH%" (
    del /f /q "%SHIM_PATH%"
    echo   Removed Resolve launcher : %SHIM_PATH%
) else (
    echo   Resolve launcher not found -- already removed: %SHIM_PATH%
)

if exist "%INSTALL_JSON%" (
    del /f /q "%INSTALL_JSON%"
    echo   Removed install metadata : %INSTALL_JSON%
) else (
    echo   install.json not found -- already removed: %INSTALL_JSON%
)

if exist "%LAUNCHER_LOG%" (
    del /f /q "%LAUNCHER_LOG%"
    echo   Removed launcher log     : %LAUNCHER_LOG%
)

echo.
if exist "%PRESETS_DIR%" (
    echo   [PRESERVED] Your saved JSON presets were NOT deleted:
    echo     %PRESETS_DIR%
) else (
    echo   [PRESERVED] Preset directory location -- none created yet:
    echo     %PRESETS_DIR%
)

if exist "%SYSTEM_SHIM_PATH%" (
    echo.
    echo   [NOTE] An all-users script also exists at:
    echo     %SYSTEM_SHIM_PATH%
    echo   Remove it manually with Administrator permissions if you installed it there.
)

echo.
echo Note: Your repository folder and .venv were left untouched. Delete the
echo       Nodecraft folder manually if you want a complete disk removal.
echo.

if "%NO_PAUSE%"=="0" (
    echo %CMDCMDLINE% | find /i "/c" >nul && pause
)
exit /b 0
