#!/usr/bin/env bash
# ============================================================================
# Nodecraft — macOS / Linux 1-Click Installer
# Installs Python 3.14+ venv, Nodecraft package, install.json pointer, and
# DaVinci Resolve `Workspace > Scripts > Nodecraft` Utility launcher shim.
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_DIR="${REPO_ROOT}/.venv"
VENV_PYTHON="${VENV_DIR}/bin/python3"
VENV_CLI="${VENV_DIR}/bin/nodecraft"

OS_NAME="$(uname -s)"
if [[ "${OS_NAME}" == "Darwin" ]]; then
  CONFIG_DIR="${NODECRAFT_CONFIG_DIR:-${HOME}/Library/Application Support/Nodecraft}"
  RESOLVE_SCRIPTS_DIR="${NODECRAFT_RESOLVE_SCRIPTS_DIR:-${HOME}/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility}"
  SYSTEM_SCRIPTS_NOTE="/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/Nodecraft.py"
else
  CONFIG_DIR="${NODECRAFT_CONFIG_DIR:-${XDG_CONFIG_HOME:-${HOME}/.config}/nodecraft}"
  RESOLVE_SCRIPTS_DIR="${NODECRAFT_RESOLVE_SCRIPTS_DIR:-${HOME}/.local/share/DaVinciResolve/Fusion/Scripts/Utility}"
  SYSTEM_SCRIPTS_NOTE="/opt/resolve/Fusion/Scripts/Utility/Nodecraft.py"
fi

echo ""
echo "========================================================================"
echo " Nodecraft Installer (${OS_NAME})"
echo " 100% Native DaVinci Resolve Studio Color Page Nodes"
echo "========================================================================"
echo ""
echo "Repository : ${REPO_ROOT}"
echo "Config dir : ${CONFIG_DIR}"
echo ""

# ----------------------------------------------------------------------------
# 1. Pre-flight check: Official CPython 3.14+ with stdlib compression.zstd
# ----------------------------------------------------------------------------
echo "[1/5] Checking Python 3.14+ runtime..."
PY_BIN=""
CANDIDATES=(
  "python3.14"
  "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
  "/opt/homebrew/bin/python3.14"
  "/usr/local/bin/python3.14"
  "python3"
  "python"
)

for cand in "${CANDIDATES[@]}"; do
  if command -v "${cand}" >/dev/null 2>&1 || [[ -x "${cand}" ]]; then
    if "${cand}" -c "import sys, compression.zstd; assert sys.version_info >= (3, 14)" >/dev/null 2>&1; then
      PY_BIN="${cand}"
      break
    fi
  fi
done

if [[ -z "${PY_BIN}" ]]; then
  echo ""
  echo "[ERROR] Compatible Python 3.14+ runtime not found!"
  echo ""
  echo "Nodecraft requires official Python 3.14 or newer from:"
  echo "  https://www.python.org/downloads/"
  echo ""
  echo "Why Python 3.14+:"
  echo "  - Uses Python 3.14 stdlib compression.zstd for lossless .drx node graphs."
  echo "  - Verified ABI stability with DaVinci Resolve Studio scripting libraries."
  echo ""
  exit 1
fi

PY_DESC="$("${PY_BIN}" -c "import sys; print(f'{sys.version.split()[0]} ({sys.executable})')")"
echo "  Found Python ${PY_DESC}"

# ----------------------------------------------------------------------------
# 2. Create or validate virtual environment (.venv)
# ----------------------------------------------------------------------------
echo ""
echo "[2/5] Preparing virtual environment (.venv)..."
if [[ -x "${VENV_PYTHON}" ]]; then
  if ! "${VENV_PYTHON}" -c "import sys, compression.zstd; assert sys.version_info >= (3, 14)" >/dev/null 2>&1; then
    echo "[ERROR] Existing .venv uses Python older than 3.14 or lacks compression.zstd."
    echo "        Please remove \"${VENV_DIR}\" and re-run installer/install.sh."
    exit 1
  fi
  echo "  Reusing verified Python 3.14+ virtual environment."
else
  echo "  Creating virtual environment at \"${VENV_DIR}\"..."
  "${PY_BIN}" -m venv "${VENV_DIR}"
fi

# ----------------------------------------------------------------------------
# 3. Install dependencies and Nodecraft package
# ----------------------------------------------------------------------------
echo ""
echo "[3/5] Installing dependencies and Nodecraft package..."
"${VENV_PYTHON}" -m pip install --upgrade-strategy only-if-needed -r "${REPO_ROOT}/requirements.txt"
"${VENV_PYTHON}" -m pip install --no-deps -e "${REPO_ROOT}"

# ----------------------------------------------------------------------------
# 4. Write install.json & install DaVinci Resolve Utility Script shim
# ----------------------------------------------------------------------------
echo ""
echo "[4/5] Registering Resolve launcher shim and install metadata..."
mkdir -p "${CONFIG_DIR}"

"${VENV_PYTHON}" - "${CONFIG_DIR}" "${REPO_ROOT}" "${VENV_DIR}" "${VENV_PYTHON}" <<'PYEOF'
import datetime
import json
import pathlib
import sys
import nodecraft

cfg_dir, repo, venv, py = sys.argv[1:5]
data = {
    "schema_version": "1.0",
    "version": nodecraft.__version__,
    "repo_root": repo,
    "venv_dir": venv,
    "python": py,
    "pythonw": "",
    "installed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
}
target = pathlib.Path(cfg_dir) / "install.json"
tmp = target.with_suffix(".json.tmp")
tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
tmp.replace(target)
print("  Wrote", target)
PYEOF

mkdir -p "${RESOLVE_SCRIPTS_DIR}"
cp "${REPO_ROOT}/installer/Nodecraft.py" "${RESOLVE_SCRIPTS_DIR}/Nodecraft.py"
chmod +x "${RESOLVE_SCRIPTS_DIR}/Nodecraft.py"

echo "  Installed Resolve script : ${RESOLVE_SCRIPTS_DIR}/Nodecraft.py"
echo "  (Optional all-users path : ${SYSTEM_SCRIPTS_NOTE} -- requires sudo)"

# ----------------------------------------------------------------------------
# 5. Post-install self-check
# ----------------------------------------------------------------------------
echo ""
echo "[5/5] Running post-install self-check..."
"${VENV_PYTHON}" -c "import compression.zstd, numpy, PIL, PySide6, nodecraft; print(f'  Verified imports OK -- Nodecraft v{nodecraft.__version__}')"
"${VENV_PYTHON}" -m nodecraft --help >/dev/null
if [[ -x "${VENV_CLI}" ]]; then
  "${VENV_CLI}" --help >/dev/null
fi

echo ""
echo "========================================================================"
echo " Nodecraft installation complete!"
echo "========================================================================"
echo ""
echo "Next steps inside DaVinci Resolve Studio (20.3+):"
if [[ "${OS_NAME}" == "Darwin" ]]; then
  echo "  * Note: Requires DaVinci Resolve Studio downloaded directly from"
  echo "    Blackmagic Design (Mac App Store sandboxed builds block scripting)."
fi
echo "  1. Enable: Preferences > System > General > External scripting using > Local"
echo "  2. Restart DaVinci Resolve Studio if it was already open."
echo "  3. Open the Color Page and keep the Gallery panel open."
echo "  4. Launch from: Workspace > Scripts > Nodecraft"
echo "     (or run directly: \"${VENV_CLI}\")"
echo ""
