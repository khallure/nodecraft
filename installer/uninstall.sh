#!/usr/bin/env bash
# ============================================================================
# Nodecraft — macOS / Linux Uninstaller
# Removes the Resolve Utility Script shim and install.json pointer while
# strictly preserving your saved JSON presets.
# ============================================================================
set -euo pipefail

OS_NAME="$(uname -s)"
if [[ "${OS_NAME}" == "Darwin" ]]; then
  CONFIG_DIR="${NODECRAFT_CONFIG_DIR:-${HOME}/Library/Application Support/Nodecraft}"
  RESOLVE_SCRIPTS_DIR="${NODECRAFT_RESOLVE_SCRIPTS_DIR:-${HOME}/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility}"
  SYSTEM_SHIM_PATH="/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/Nodecraft.py"
else
  CONFIG_DIR="${NODECRAFT_CONFIG_DIR:-${XDG_CONFIG_HOME:-${HOME}/.config}/nodecraft}"
  RESOLVE_SCRIPTS_DIR="${NODECRAFT_RESOLVE_SCRIPTS_DIR:-${HOME}/.local/share/DaVinciResolve/Fusion/Scripts/Utility}"
  SYSTEM_SHIM_PATH="/opt/resolve/Fusion/Scripts/Utility/Nodecraft.py"
fi

SHIM_PATH="${RESOLVE_SCRIPTS_DIR}/Nodecraft.py"
INSTALL_JSON="${CONFIG_DIR}/install.json"
LAUNCHER_LOG="${CONFIG_DIR}/launcher.log"
PRESETS_DIR="${CONFIG_DIR}/presets"

echo ""
echo "========================================================================"
echo " Nodecraft Uninstaller (${OS_NAME})"
echo "========================================================================"
echo ""

if [[ -f "${SHIM_PATH}" ]]; then
  rm -f "${SHIM_PATH}"
  echo "  Removed Resolve launcher : ${SHIM_PATH}"
else
  echo "  Resolve launcher not found (already removed): ${SHIM_PATH}"
fi

if [[ -f "${INSTALL_JSON}" ]]; then
  rm -f "${INSTALL_JSON}"
  echo "  Removed install metadata : ${INSTALL_JSON}"
else
  echo "  install.json not found (already removed): ${INSTALL_JSON}"
fi

if [[ -f "${LAUNCHER_LOG}" ]]; then
  rm -f "${LAUNCHER_LOG}"
  echo "  Removed launcher log     : ${LAUNCHER_LOG}"
fi

echo ""
if [[ -d "${PRESETS_DIR}" ]]; then
  echo "  [PRESERVED] Your saved JSON presets were NOT deleted:"
  echo "    ${PRESETS_DIR}"
else
  echo "  [PRESERVED] Preset directory location (none created yet):"
  echo "    ${PRESETS_DIR}"
fi

if [[ -f "${SYSTEM_SHIM_PATH}" ]]; then
  echo ""
  echo "  [NOTE] An all-users script also exists at:"
  echo "    ${SYSTEM_SHIM_PATH}"
  echo "  Remove it manually with sudo if you installed it there."
fi

echo ""
echo "Note: Your repository folder and .venv were left untouched. Delete the"
echo "      Nodecraft folder manually if you want a complete disk removal."
echo ""
