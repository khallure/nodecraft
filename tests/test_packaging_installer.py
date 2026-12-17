"""Packaging, cross-platform installer, and Resolve launcher shim unit tests."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

import tests._bootstrap  # noqa: F401
import nodecraft

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = REPO_ROOT / "installer"
SHIM_PATH = INSTALLER_DIR / "Nodecraft.py"


def _load_launcher_module():
    spec = importlib.util.spec_from_file_location("nodecraft_resolve_shim", SHIM_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load launcher shim from {SHIM_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _find_gnu_bash() -> str | None:
    """Locate a working GNU bash binary (skipping unconfigured WSL stubs on Windows)."""
    candidates = []
    if os.name == "nt":
        candidates.extend(
            [
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ]
        )
    which_bash = shutil.which("bash")
    if which_bash:
        candidates.append(which_bash)

    for cand in candidates:
        if not cand or not Path(cand).is_file():
            continue
        try:
            proc = subprocess.run(
                [cand, "-c", "echo ok"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip() == "ok":
                return cand
        except OSError:
            continue
    return None


class PackagingMetadataTests(unittest.TestCase):
    def test_pyproject_matches_package_version_and_contract(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        self.assertTrue(pyproject_path.is_file())
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

        project = data["project"]
        self.assertEqual(project["name"], "nodecraft")
        self.assertEqual(project["version"], nodecraft.__version__)
        self.assertEqual(project["requires-python"], ">=3.14")
        self.assertEqual(project["scripts"]["nodecraft"], "nodecraft.app:main")

        dep_names = {d.split(">=")[0].split("==")[0].strip() for d in project["dependencies"]}
        self.assertTrue({"PySide6", "numpy", "Pillow"}.issubset(dep_names))

    def test_requirements_license_and_changelog_exist(self) -> None:
        req_text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
        for pkg in ("PySide6>=6.8", "numpy>=2.0", "Pillow>=11.0"):
            self.assertIn(pkg, req_text)

        license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Nodecraft Contributors", license_text)

        changelog_text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"[{nodecraft.__version__}]", changelog_text)
        self.assertIn("[1.0.0]", changelog_text)


class ResolveLauncherShimTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.shim = _load_launcher_module()

    def test_config_dir_resolution_across_os(self) -> None:
        win_dir = self.shim.get_config_dir(
            system_name="Windows",
            env={"APPDATA": r"D:\Profiles\Demo\AppData\Roaming"},
        )
        self.assertEqual(
            str(win_dir).replace("\\", "/"),
            "D:/Profiles/Demo/AppData/Roaming/Nodecraft",
        )

        mac_dir = self.shim.get_config_dir(
            system_name="Darwin",
            env={},
            home="/Users/demo",
        )
        self.assertEqual(
            str(mac_dir).replace("\\", "/"),
            "/Users/demo/Library/Application Support/Nodecraft",
        )

        linux_dir = self.shim.get_config_dir(
            system_name="Linux",
            env={"XDG_CONFIG_HOME": "/home/demo/.cfg"},
            home="/home/demo",
        )
        self.assertEqual(
            str(linux_dir).replace("\\", "/"),
            "/home/demo/.cfg/nodecraft",
        )

        override_dir = self.shim.get_config_dir(
            system_name="Windows",
            env={"NODECRAFT_CONFIG_DIR": "/tmp/custom_nc"},
        )
        self.assertEqual(str(override_dir).replace("\\", "/"), "/tmp/custom_nc")

    def test_windows_launch_spec_uses_pythonw_and_detached_flags(self) -> None:
        cfg = {
            "repo_root": r"D:\Tools\Nodecraft",
            "venv_dir": r"D:\Tools\Nodecraft\.venv",
            "python": r"D:\Tools\Nodecraft\.venv\Scripts\python.exe",
            "pythonw": r"D:\Tools\Nodecraft\.venv\Scripts\pythonw.exe",
        }
        spec = self.shim.build_launch_spec(
            cfg,
            extra_args=["--offline", "--auto-close-ms", "500"],
            system_name="Windows",
            base_env={
                "PATH": r"C:\Windows\System32",
                "PYTHONHOME": r"C:\ResolveEmbeddedPython",
                "QT_PLUGIN_PATH": r"C:\ResolveQt\plugins",
                "QT_QPA_PLATFORM_PLUGIN_PATH": r"C:\ResolveQt\platforms",
            },
            prefer_windowless=True,
            check_exists=False,
        )
        self.assertEqual(
            spec["cmd"],
            [
                r"D:\Tools\Nodecraft\.venv\Scripts\pythonw.exe",
                "-m",
                "nodecraft",
                "--offline",
                "--auto-close-ms",
                "500",
            ],
        )
        kwargs = spec["popen_kwargs"]
        expected_flags = (
            self.shim.WIN_CREATE_NEW_PROCESS_GROUP | self.shim.WIN_DETACHED_PROCESS
        )
        self.assertEqual(kwargs["creationflags"] & expected_flags, expected_flags)
        self.assertNotIn("start_new_session", kwargs)
        self.assertEqual(kwargs["cwd"], r"D:\Tools\Nodecraft")
        self.assertNotIn("PYTHONHOME", kwargs["env"])
        self.assertNotIn("QT_PLUGIN_PATH", kwargs["env"])
        self.assertNotIn("QT_QPA_PLATFORM_PLUGIN_PATH", kwargs["env"])
        self.assertEqual(kwargs["env"]["PYTHONUTF8"], "1")
        self.assertIn(r"D:\Tools\Nodecraft\src", kwargs["env"]["PYTHONPATH"])

    def test_macos_launch_spec_uses_python3_and_new_session(self) -> None:
        cfg = {
            "repo_root": "/opt/tools/nodecraft",
            "venv_dir": "/opt/tools/nodecraft/.venv",
            "python": "/opt/tools/nodecraft/.venv/bin/python3",
            "pythonw": "",
        }
        spec = self.shim.build_launch_spec(
            cfg,
            extra_args=["--tab", "match"],
            system_name="Darwin",
            base_env={"PATH": "/usr/bin", "PYTHONHOME": "/Resolve/Python"},
            prefer_windowless=True,
            check_exists=False,
        )
        self.assertEqual(
            spec["cmd"],
            ["/opt/tools/nodecraft/.venv/bin/python3", "-m", "nodecraft", "--tab", "match"],
        )
        kwargs = spec["popen_kwargs"]
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("creationflags", kwargs)
        self.assertNotIn("PYTHONHOME", kwargs["env"])
        self.assertIn("/opt/tools/nodecraft/src", kwargs["env"]["PYTHONPATH"])

    def test_missing_install_json_logs_clean_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "empty_cfg"
            fake_external_script = Path(tmp) / "ResolveUtility" / "Nodecraft.py"
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                rc = self.shim.launch_nodecraft(
                    extra_args=[],
                    dry_run=True,
                    config_dir=cfg_dir,
                    script_path=fake_external_script,
                )
            self.assertEqual(rc, 1)
            err = stderr_buf.getvalue()
            self.assertIn("install.json", err)
            self.assertIn("installer", err)

            log_file = cfg_dir / "launcher.log"
            self.assertTrue(log_file.is_file())
            self.assertIn("install.json", log_file.read_text(encoding="utf-8"))

    def test_dry_run_reads_install_json_and_outputs_valid_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_dir = tmp_path / "cfg"
            cfg_dir.mkdir()
            fake_py = tmp_path / "python_stub.exe"
            fake_py.write_text("", encoding="utf-8")
            (cfg_dir / "install.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "repo_root": str(REPO_ROOT),
                        "venv_dir": str(tmp_path),
                        "python": str(fake_py),
                        "pythonw": str(fake_py),
                    }
                ),
                encoding="utf-8",
            )
            stdout_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf):
                rc = self.shim.launch_nodecraft(
                    extra_args=["--offline"],
                    dry_run=True,
                    config_dir=cfg_dir,
                    script_path=tmp_path / "Nodecraft.py",
                )
            self.assertEqual(rc, 0)
            payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(payload["cmd"], [str(fake_py), "-m", "nodecraft", "--offline"])
            self.assertEqual(payload["cwd"], str(REPO_ROOT))


class InstallerScriptsHygieneTests(unittest.TestCase):
    def test_shell_scripts_use_strict_lf_and_pass_bash_syntax(self) -> None:
        bash_bin = _find_gnu_bash()
        for name in ("install.sh", "uninstall.sh"):
            script = INSTALLER_DIR / name
            self.assertTrue(script.is_file(), f"Missing {script}")
            raw = script.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"{name} must use LF line endings, not CRLF")
            self.assertNotIn(b"\r", raw, f"{name} contains stray CR byte")
            text = raw.decode("utf-8")
            self.assertTrue(text.startswith("#!/usr/bin/env bash\n"))
            self.assertIn("set -euo pipefail", text)
            if bash_bin:
                proc = subprocess.run(
                    [bash_bin, "-n", str(script)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"bash -n failed on {name}: {proc.stderr}",
                )

    def test_batch_scripts_use_crlf_and_exist(self) -> None:
        for name in ("install.bat", "uninstall.bat"):
            script = INSTALLER_DIR / name
            self.assertTrue(script.is_file(), f"Missing {script}")
            raw = script.read_bytes()
            self.assertIn(b"\r\n", raw, f"{name} must use CRLF line endings")
            # Ensure no bare LF outside CRLF pairs
            without_crlf = raw.replace(b"\r\n", b"")
            self.assertNotIn(b"\n", without_crlf, f"{name} contains non-CRLF LF bytes")


if __name__ == "__main__":
    unittest.main()
