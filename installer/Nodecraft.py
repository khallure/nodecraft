#!/usr/bin/env python3
"""DaVinci Resolve `Workspace > Scripts > Nodecraft` detached launcher shim.

Intentionally uses only Python 3.6+ standard library modules so DaVinci Resolve's
embedded Python runtime can invoke it cleanly regardless of which Python version
Resolve hosts internally. All grading and UI work runs in Nodecraft's isolated
Python 3.14+ virtual environment located via OS-standard `install.json`.
"""

import datetime
import json
import os
import platform
import subprocess
import sys
import traceback
from pathlib import Path

SCHEMA_VERSION = "1.0"
MAX_LOG_BYTES = 262144  # 256 KiB

# Detached process creation flags on Windows (defined explicitly so cross-platform
# unit tests on macOS/Linux can verify exact Windows spawn semantics).
WIN_DETACHED_PROCESS = 0x00000008
WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200

# Environment variables injected by DaVinci Resolve / Fusion that can conflict
# with an external Python 3.14 + PySide6 virtual environment.
ISOLATED_ENV_STRIP_KEYS = (
    "PYTHONHOME",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
)


class InstallConfigError(RuntimeError):
    """Raised when Nodecraft's install metadata or virtual environment is missing."""


def get_config_dir(system_name=None, env=None, home=None):
    """Return the OS-standard Nodecraft user configuration directory."""
    env_map = os.environ if env is None else env
    override = env_map.get("NODECRAFT_CONFIG_DIR")
    if override:
        return Path(override).expanduser()

    sys_name = platform.system() if system_name is None else system_name
    home_dir = Path.home() if home is None else Path(home)

    if sys_name == "Windows":
        appdata = env_map.get("APPDATA")
        base = Path(appdata) if appdata else (home_dir / "AppData" / "Roaming")
        return base / "Nodecraft"
    if sys_name == "Darwin":
        return home_dir / "Library" / "Application Support" / "Nodecraft"

    xdg = env_map.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (home_dir / ".config")
    return base / "nodecraft"


def get_install_json_path(config_dir=None, system_name=None, env=None, home=None):
    """Return the expected path to `install.json`."""
    base = (
        Path(config_dir)
        if config_dir is not None
        else get_config_dir(system_name=system_name, env=env, home=home)
    )
    return base / "install.json"


def _discover_repo_fallback(script_path, system_name=None):
    """Fallback when executed directly from `<repo>/installer/Nodecraft.py`."""
    if not script_path:
        return None
    try:
        repo_root = Path(script_path).resolve().parent.parent
    except OSError:
        return None

    init_file = repo_root / "src" / "nodecraft" / "__init__.py"
    venv_dir = repo_root / ".venv"
    if not init_file.is_file() or not venv_dir.is_dir():
        return None

    sys_name = platform.system() if system_name is None else system_name
    if sys_name == "Windows":
        py_exe = venv_dir / "Scripts" / "python.exe"
        pyw_exe = venv_dir / "Scripts" / "pythonw.exe"
        if not py_exe.is_file() and not pyw_exe.is_file():
            return None
        return {
            "schema_version": SCHEMA_VERSION,
            "repo_root": str(repo_root),
            "venv_dir": str(venv_dir),
            "python": str(py_exe),
            "pythonw": str(pyw_exe),
        }

    py_exe = venv_dir / "bin" / "python3"
    if not py_exe.is_file():
        py_exe = venv_dir / "bin" / "python"
    if not py_exe.is_file():
        return None
    return {
        "schema_version": SCHEMA_VERSION,
        "repo_root": str(repo_root),
        "venv_dir": str(venv_dir),
        "python": str(py_exe),
        "pythonw": "",
    }


def load_install_config(
    config_dir=None,
    script_path=None,
    system_name=None,
    env=None,
    home=None,
):
    """Load Nodecraft installation paths from `install.json` or local checkout."""
    cfg_dir = (
        Path(config_dir)
        if config_dir is not None
        else get_config_dir(system_name=system_name, env=env, home=home)
    )
    install_file = cfg_dir / "install.json"

    if install_file.is_file():
        try:
            raw = json.loads(install_file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise InstallConfigError(
                "Nodecraft install configuration is unreadable ({0}): {1}. "
                "Please re-run installer/install.bat (Windows) or "
                "installer/install.sh (macOS/Linux).".format(install_file, exc)
            ) from exc

        if not isinstance(raw, dict):
            raise InstallConfigError(
                "Invalid install.json format at {0}. Please re-run the Nodecraft installer.".format(
                    install_file
                )
            )
        if not (raw.get("python") or raw.get("pythonw") or raw.get("venv_dir")):
            raise InstallConfigError(
                "Incomplete install.json at {0}: missing Python interpreter path. "
                "Please re-run the Nodecraft installer.".format(install_file)
            )
        return raw

    fallback = _discover_repo_fallback(script_path, system_name=system_name)
    if fallback is not None:
        return fallback

    sys_name = platform.system() if system_name is None else system_name
    installer_hint = (
        "installer\\install.bat" if sys_name == "Windows" else "installer/install.sh"
    )
    raise InstallConfigError(
        "Nodecraft installation metadata was not found at {0}. "
        "Please run {1} from your Nodecraft folder first.".format(
            install_file, installer_hint
        )
    )


def _join_path_for_os(parts, system_name):
    sep = "\\" if system_name == "Windows" else "/"
    cleaned = [str(p).rstrip("/\\") for p in parts if p]
    return sep.join(cleaned)


def resolve_interpreter(
    install_cfg,
    system_name=None,
    prefer_windowless=True,
    check_exists=True,
):
    """Select the `.venv` Python interpreter (`pythonw.exe` on Windows, `python3` on POSIX)."""
    sys_name = platform.system() if system_name is None else system_name
    venv_dir = str(install_cfg.get("venv_dir") or "").strip()

    candidates = []
    if sys_name == "Windows":
        if prefer_windowless:
            if install_cfg.get("pythonw"):
                candidates.append(str(install_cfg["pythonw"]))
            elif venv_dir:
                candidates.append(_join_path_for_os([venv_dir, "Scripts", "pythonw.exe"], sys_name))
        if install_cfg.get("python"):
            candidates.append(str(install_cfg["python"]))
        elif venv_dir:
            candidates.append(_join_path_for_os([venv_dir, "Scripts", "python.exe"], sys_name))
    else:
        if install_cfg.get("python"):
            candidates.append(str(install_cfg["python"]))
        elif venv_dir:
            candidates.append(_join_path_for_os([venv_dir, "bin", "python3"], sys_name))
            candidates.append(_join_path_for_os([venv_dir, "bin", "python"], sys_name))

    if not candidates:
        raise InstallConfigError(
            "No Python interpreter path configured in install.json. "
            "Please re-run the Nodecraft installer."
        )

    if not check_exists:
        return candidates[0]

    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate

    raise InstallConfigError(
        "Configured Nodecraft Python interpreter does not exist: {0}. "
        "Please re-run the Nodecraft installer.".format(", ".join(candidates))
    )


def build_launch_spec(
    install_cfg,
    extra_args=None,
    system_name=None,
    base_env=None,
    prefer_windowless=True,
    check_exists=True,
):
    """Build detached subprocess command, environment, cwd, and Popen kwargs."""
    sys_name = platform.system() if system_name is None else system_name
    interpreter = resolve_interpreter(
        install_cfg,
        system_name=sys_name,
        prefer_windowless=prefer_windowless,
        check_exists=check_exists,
    )

    cmd = [interpreter, "-m", "nodecraft"]
    if extra_args:
        cmd.extend(str(arg) for arg in extra_args)

    env = dict(os.environ if base_env is None else base_env)
    for key in ISOLATED_ENV_STRIP_KEYS:
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"

    repo_root = str(install_cfg.get("repo_root") or "").strip()
    if repo_root:
        src_dir = _join_path_for_os([repo_root, "src"], sys_name)
        path_sep = ";" if sys_name == "Windows" else ":"
        existing_pp = env.get("PYTHONPATH", "")
        existing_parts = [p for p in existing_pp.split(path_sep) if p]
        if src_dir not in existing_parts:
            env["PYTHONPATH"] = (
                src_dir + path_sep + existing_pp if existing_pp else src_dir
            )

    popen_kwargs = {
        "env": env,
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
    }
    if repo_root:
        if not check_exists or Path(repo_root).is_dir():
            popen_kwargs["cwd"] = repo_root

    if sys_name == "Windows":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", WIN_CREATE_NEW_PROCESS_GROUP)
        flags |= getattr(subprocess, "DETACHED_PROCESS", WIN_DETACHED_PROCESS)
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    return {
        "cmd": cmd,
        "popen_kwargs": popen_kwargs,
        "interpreter": interpreter,
        "repo_root": repo_root,
    }


def _append_log(log_path, message):
    """Write a timestamped line to the local launcher log safely."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.is_file() and log_path.stat().st_size > MAX_LOG_BYTES:
            log_path.write_text("", encoding="utf-8")
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write("[{0}] {1}\n".format(stamp, message))
    except OSError:
        pass


def launch_nodecraft(
    extra_args=None,
    dry_run=False,
    wait=False,
    use_console=False,
    config_dir=None,
    script_path=None,
):
    """Resolve Nodecraft `.venv` and spawn the panel cleanly detached from Resolve."""
    cfg_dir = (
        Path(config_dir)
        if config_dir is not None
        else get_config_dir()
    )
    log_path = cfg_dir / "launcher.log"

    try:
        resolved_script = script_path
        if resolved_script is None and "__file__" in globals():
            resolved_script = __file__
        install_cfg = load_install_config(
            config_dir=cfg_dir,
            script_path=resolved_script,
        )
        spec = build_launch_spec(
            install_cfg,
            extra_args=extra_args,
            prefer_windowless=not use_console,
            check_exists=True,
        )
    except Exception as exc:
        err_msg = "Nodecraft launch error: {0}".format(exc)
        _append_log(log_path, err_msg)
        sys.stderr.write(err_msg + "\n")
        return 1

    if dry_run:
        summary = {
            "cmd": spec["cmd"],
            "cwd": spec["popen_kwargs"].get("cwd", ""),
            "log_path": str(log_path),
        }
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        return 0

    _append_log(log_path, "Launching: {0}".format(" ".join(spec["cmd"])))
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_handle:
            popen_kwargs = dict(spec["popen_kwargs"])
            if not use_console:
                popen_kwargs["stdout"] = log_handle
                popen_kwargs["stderr"] = log_handle
            proc = subprocess.Popen(spec["cmd"], **popen_kwargs)
        if wait:
            return int(proc.wait())
        return 0
    except Exception as exc:
        err_msg = "Failed to spawn Nodecraft process: {0}\n{1}".format(
            exc, traceback.format_exc()
        )
        _append_log(log_path, err_msg)
        sys.stderr.write("Nodecraft launch failed: {0}\nSee log: {1}\n".format(exc, log_path))
        return 1


def _parse_launcher_args(argv):
    """Split launcher-only flags from arguments forwarded to `python -m nodecraft`."""
    dry_run = False
    wait = False
    use_console = False
    config_dir = None
    forwarded = []

    idx = 0
    args = list(argv or [])
    while idx < len(args):
        token = args[idx]
        if token == "--dry-run":
            dry_run = True
        elif token == "--wait":
            wait = True
        elif token == "--console":
            use_console = True
        elif token == "--config-dir" and idx + 1 < len(args):
            config_dir = args[idx + 1]
            idx += 1
        else:
            forwarded.append(token)
        idx += 1

    return dry_run, wait, use_console, config_dir, forwarded


def main(argv=None):
    """CLI and DaVinci Resolve Utility Script entrypoint."""
    raw_args = sys.argv[1:] if argv is None else list(argv)
    dry_run, wait, use_console, config_dir, forwarded = _parse_launcher_args(raw_args)
    return launch_nodecraft(
        extra_args=forwarded,
        dry_run=dry_run,
        wait=wait,
        use_console=use_console,
        config_dir=config_dir,
    )


if __name__ == "__main__":
    # Inside DaVinci Resolve's embedded Fusion script host, avoid raising
    # SystemExit so Resolve's Console stays completely clean on success.
    _in_resolve_host = ("fusion" in globals()) or ("bmd" in globals())
    if _in_resolve_host:
        main([])
    else:
        raise SystemExit(main(sys.argv[1:]))
