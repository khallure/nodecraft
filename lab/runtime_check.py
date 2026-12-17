"""Gate 1: Python runtime, PySide6, and DaVinci Resolve Studio scripting check.

Cross-platform diagnostic script verifying:
1. Active Python version and executable path.
2. PySide6 / Qt6 import and widget capability.
3. DaVinciResolveScript (`fusionscript.dll` / `fusionscript.so`) loadability.
4. Live connection to a running DaVinci Resolve Studio instance, current project,
   timeline, and active Color Page clip node graph inspection.
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any


def resolve_sdk_paths() -> tuple[Path, Path]:
    """Return default Resolve Scripting Modules dir and fusionscript library path."""
    system = platform.system()
    if system == "Windows":
        program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        modules_dir = (
            program_data
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Support"
            / "Developer"
            / "Scripting"
            / "Modules"
        )
        lib_path = program_files / "Blackmagic Design" / "DaVinci Resolve" / "fusionscript.dll"
    elif system == "Darwin":
        modules_dir = Path(
            "/Library/Application Support/Blackmagic Design/DaVinci Resolve"
            "/Developer/Scripting/Modules"
        )
        lib_path = Path(
            "/Applications/DaVinci Resolve/DaVinci Resolve.app"
            "/Contents/Libraries/Fusion/fusionscript.so"
        )
    else:
        modules_dir = Path("/opt/resolve/Developer/Scripting/Modules")
        lib_path = Path("/opt/resolve/libs/Fusion/fusionscript.so")

    env_api = os.environ.get("RESOLVE_SCRIPT_API")
    if env_api:
        modules_dir = Path(env_api) / "Modules"

    env_lib = os.environ.get("RESOLVE_SCRIPT_LIB")
    if env_lib:
        lib_path = Path(env_lib)

    return modules_dir, lib_path


def load_resolve_module() -> Any:
    """Import DaVinciResolveScript using OS-appropriate paths."""
    modules_dir, lib_path = resolve_sdk_paths()
    if str(modules_dir) not in sys.path:
        sys.path.insert(0, str(modules_dir))
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", str(lib_path))
    import DaVinciResolveScript as dvr  # type: ignore[import-not-found]

    return dvr


def check_pyside6() -> dict[str, Any]:
    """Verify PySide6 imports cleanly."""
    try:
        import PySide6
        from PySide6 import QtCore, QtWidgets

        return {
            "ok": True,
            "pyside6_version": PySide6.__version__,
            "qt_version": QtCore.__version__,
            "widgets_ready": hasattr(QtWidgets, "QApplication"),
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def check_resolve_connection() -> dict[str, Any]:
    """Attempt to import fusionscript and connect to a live Resolve session."""
    modules_dir, lib_path = resolve_sdk_paths()
    info: dict[str, Any] = {
        "modules_dir_exists": modules_dir.exists(),
        "lib_exists": lib_path.exists(),
        "module_loaded": False,
        "connected": False,
    }
    try:
        dvr = load_resolve_module()
        info["module_loaded"] = True
        info["module_repr"] = repr(dvr)
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info

    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        info["note"] = (
            "Resolve instance not reachable. Ensure DaVinci Resolve Studio is running "
            "and Preferences > System > General > External scripting using = Local."
        )
        return info

    info["connected"] = True
    info["product"] = resolve.GetProductName()
    info["version"] = resolve.GetVersionString()
    info["current_page"] = resolve.GetCurrentPage()

    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if project:
        info["project_name"] = project.GetName()
        timeline = project.GetCurrentTimeline()
        if timeline:
            info["timeline_name"] = timeline.GetName()
            item = timeline.GetCurrentVideoItem()
            if item:
                info["current_clip"] = item.GetName()
                graph = item.GetNodeGraph()
                if graph:
                    num_nodes = graph.GetNumNodes()
                    nodes = []
                    for idx in range(1, num_nodes + 1):
                        nodes.append(
                            {
                                "index": idx,
                                "label": graph.GetNodeLabel(idx),
                                "tools": graph.GetToolsInNode(idx),
                            }
                        )
                    info["node_graph"] = {"count": num_nodes, "nodes": nodes}
    return info


def main() -> int:
    print("=== Nodecraft Gate 1: Runtime & Resolve API Check ===")
    print(f"OS         : {platform.system()} {platform.release()} ({platform.machine()})")
    print(f"Python     : {sys.version.splitlines()[0]}")
    print(f"Executable : {sys.executable}")

    qt_result = check_pyside6()
    print("\n[PySide6]")
    for key, value in qt_result.items():
        print(f"  {key}: {value}")

    resolve_result = check_resolve_connection()
    print("\n[DaVinci Resolve Scripting]")
    for key, value in resolve_result.items():
        print(f"  {key}: {value}")

    if not qt_result.get("ok") or not resolve_result.get("module_loaded"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
