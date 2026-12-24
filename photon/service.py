"""Install and manage the Photon system service: systemd on Linux, the Service Control Manager on Windows."""

from __future__ import annotations

import argparse
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .config import DEFAULT_COLOR_HEX, DEFAULT_CONFIG_PATH


UNIT_NAME = "photon.service"
# SELinux policies label /opt/*/bin as bin_t, which systemd may execute. Files under
# /usr/local/lib get lib_t instead.
INSTALL_DIRECTORY = Path("/opt/photon")
INSTALLED_EXECUTABLE = INSTALL_DIRECTORY / "bin" / "photon"
COMMAND_PATH = Path("/usr/local/bin/photon")
UNIT_PATH = Path("/etc/systemd/system") / UNIT_NAME
CONFIG_PATH = DEFAULT_CONFIG_PATH

# Installation layout of Photon 0.3.0 and earlier, migrated by ``install``.
PREVIOUS_INSTALL_DIRECTORY = Path("/usr/local/lib/photon")
PREVIOUS_INSTALLED_EXECUTABLE = PREVIOUS_INSTALL_DIRECTORY / "photon"

SELINUX_ROOT = Path("/sys/fs/selinux")
STARTUP_CHECKS = 5

# Installation layout of the project's former name, migrated by ``install``.
LEGACY_UNIT_NAME = "kira-lights.service"
LEGACY_INSTALL_DIRECTORY = Path("/usr/local/lib/kira-lights")
LEGACY_INSTALLED_EXECUTABLE = LEGACY_INSTALL_DIRECTORY / "kira-lights"
LEGACY_COMMAND_PATH = Path("/usr/local/bin/kira-lights")
LEGACY_UNIT_PATH = Path("/etc/systemd/system") / LEGACY_UNIT_NAME
LEGACY_CONFIG_PATH = Path("/etc/kira-lights/config.toml")


def check_dependencies() -> int:
    """Check runtime requirements without opening devices or changing the host."""
    failures = []
    if sys.platform != "linux":
        failures.append("Linux is required")
    if not shutil.which("systemctl") or not Path("/run/systemd/system").is_dir():
        failures.append("systemd must be installed and running as the system init")
    if _selinux_enabled() and not shutil.which("restorecon"):
        failures.append("SELinux is enabled but restorecon was not found (package policycoreutils)")
    for name in ("hidraw", "pyudev"):
        try:
            module = importlib.import_module(name)
            if name == "pyudev":
                module.Context()  # Load libudev without probing or opening devices.
        except (ImportError, OSError, RuntimeError) as exc:
            failures.append(f"{name} runtime unavailable: {exc}")
    for failure in failures:
        print(f"missing: {failure}", file=sys.stderr)
    if failures:
        print("The bundle includes Python, hidapi and pyudev. The host must provide "
              "libudev (libudev1 on Debian/Ubuntu; systemd-libs on Fedora).", file=sys.stderr)
    else:
        print("Runtime dependencies available: Linux, systemd, hidapi and libudev.")
    if not list(Path("/dev").glob("i2c-*")):
        print("RAM prerequisite: no /dev/i2c-* nodes found. The host needs i2c-dev, "
              "the SMBus adapter driver and kernel-bound spd5118 hubs. "
              "The installed service loads i2c-dev; this check changed nothing.")
    print("The service runs as root for hidraw and SMBus access. "
          "Hardware compatibility is verified separately by targeted probes.")
    return 1 if failures else 0


def unit_contents() -> str:
    return f"""[Unit]
Description=Photon RGB controller
After=local-fs.target systemd-udevd.service modprobe@i2c_dev.service
Wants=systemd-udevd.service modprobe@i2c_dev.service

[Service]
Type=exec
ExecStart={COMMAND_PATH} monitor --config {CONFIG_PATH}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def _write_file(path: Path, contents: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as temporary:
        temporary.write(contents)
        temporary_path = Path(temporary.name)
    temporary_path.chmod(mode)
    temporary_path.replace(path)


def _copy_executable(source: Path) -> None:
    INSTALLED_EXECUTABLE.parent.mkdir(parents=True, exist_ok=True)
    temporary = INSTALLED_EXECUTABLE.with_name(".photon.new")
    temporary.unlink(missing_ok=True)
    # Contents only: copy2 would also copy the SELinux label of the download folder,
    # which systemd may not execute.
    shutil.copyfile(source, temporary)
    temporary.chmod(0o755)
    temporary.replace(INSTALLED_EXECUTABLE)


def _is_managed_command_link() -> bool:
    try:
        return COMMAND_PATH.is_symlink() and os.readlink(COMMAND_PATH) in (
            str(INSTALLED_EXECUTABLE),
            str(PREVIOUS_INSTALLED_EXECUTABLE),
        )
    except OSError:
        return False


def _validate_command_path() -> None:
    if COMMAND_PATH.exists() or COMMAND_PATH.is_symlink():
        if not _is_managed_command_link():
            raise RuntimeError(f"refusing to replace existing command path {COMMAND_PATH}")


def _install_command_link() -> None:
    _validate_command_path()
    COMMAND_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = COMMAND_PATH.with_name(".photon.new")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(INSTALLED_EXECUTABLE)
    temporary.replace(COMMAND_PATH)


def _selinux_enabled() -> bool:
    return (SELINUX_ROOT / "enforce").exists()


def _restore_selinux_labels() -> None:
    """Give the installed files the labels of the host's SELinux policy."""
    if not _selinux_enabled():
        return
    paths = [str(path) for path in (INSTALL_DIRECTORY, COMMAND_PATH, UNIT_PATH, CONFIG_PATH.parent)]
    completed = subprocess.run(["restorecon", "-RF", *paths], check=False, env=_host_environment())
    if completed.returncode:
        raise RuntimeError(f"restorecon failed with exit code {completed.returncode}")


def _migrate_legacy_install() -> None:
    """Replace a kira-lights installation, keeping its color configuration."""
    if LEGACY_CONFIG_PATH.is_file() and not CONFIG_PATH.exists():
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEGACY_CONFIG_PATH, CONFIG_PATH)
        print(f"Copied {LEGACY_CONFIG_PATH} to {CONFIG_PATH}; the original is kept.")
    if LEGACY_UNIT_PATH.exists():
        _systemctl("disable", "--now", LEGACY_UNIT_NAME)
        LEGACY_UNIT_PATH.unlink()
        print(f"Stopped and removed {LEGACY_UNIT_NAME}.")
    try:
        legacy_link = LEGACY_COMMAND_PATH.is_symlink() and os.readlink(LEGACY_COMMAND_PATH) == str(
            LEGACY_INSTALLED_EXECUTABLE
        )
    except OSError:
        legacy_link = False
    if legacy_link:
        LEGACY_COMMAND_PATH.unlink()
    if LEGACY_INSTALL_DIRECTORY.exists():
        shutil.rmtree(LEGACY_INSTALL_DIRECTORY)


def _host_environment() -> dict[str, str]:
    """The environment without PyInstaller's library path, so host tools load host libraries."""
    environment = dict(os.environ)
    original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        environment["LD_LIBRARY_PATH"] = original
    elif getattr(sys, "frozen", False):
        environment.pop("LD_LIBRARY_PATH", None)
    return environment


def _systemctl(*arguments: str, check: bool = True) -> int:
    completed = subprocess.run(["systemctl", *arguments], check=False, env=_host_environment())
    if check and completed.returncode:
        raise RuntimeError(f"systemctl {' '.join(arguments)} failed with exit code {completed.returncode}")
    return completed.returncode


def _verify_running() -> None:
    """Fail when the service does not stay up for a few seconds after its start."""
    for _ in range(STARTUP_CHECKS):
        time.sleep(1)
        if _systemctl("is-active", "--quiet", UNIT_NAME, check=False):
            raise RuntimeError(f"{UNIT_NAME} is installed but not running; see journalctl -u {UNIT_NAME} -b")


def _require_root() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("this operation requires root; run it with sudo")


def _is_bundle(executable: Path) -> bool:
    return bool(getattr(sys, "frozen", False)) and executable.is_file()


def install(executable: Path) -> None:
    _require_root()
    if not _is_bundle(executable):
        raise RuntimeError("service install must be run from the PyInstaller bundle (dist/photon)")
    _validate_command_path()
    if check_dependencies():
        raise RuntimeError("resolve the reported dependencies before installing")
    _migrate_legacy_install()
    _copy_executable(executable)
    _install_command_link()
    if not CONFIG_PATH.exists():
        _write_file(CONFIG_PATH, f'color = "{DEFAULT_COLOR_HEX}"\n', 0o644)
    _write_file(UNIT_PATH, unit_contents(), 0o644)
    _restore_selinux_labels()
    _systemctl("daemon-reload")
    _systemctl("enable", UNIT_NAME)
    # Restart rather than start: an already-active unit would keep its old bundle.
    _systemctl("restart", UNIT_NAME)
    _verify_running()
    if PREVIOUS_INSTALL_DIRECTORY.exists():
        shutil.rmtree(PREVIOUS_INSTALL_DIRECTORY)


def uninstall() -> None:
    _require_root()
    _systemctl("disable", "--now", UNIT_NAME, check=False)
    UNIT_PATH.unlink(missing_ok=True)
    if _is_managed_command_link():
        COMMAND_PATH.unlink()
    for directory in (INSTALL_DIRECTORY, PREVIOUS_INSTALL_DIRECTORY):
        if directory.exists():
            shutil.rmtree(directory)
    _systemctl("daemon-reload")


def status() -> int:
    return _systemctl("status", "--no-pager", UNIT_NAME, check=False)


def restart() -> None:
    _require_root()
    _systemctl("restart", UNIT_NAME)


def main(argv: list[str] | None = None, *, executable: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall", "status", "restart", "check"))
    args = parser.parse_args(argv)
    source = (executable or Path(sys.argv[0])).resolve()
    if sys.platform == "win32":
        from .windows_service import main as windows_main

        return windows_main(args.action, source)
    if args.action == "check":
        return check_dependencies()
    if args.action == "install":
        install(source)
    elif args.action == "uninstall":
        uninstall()
    elif args.action == "restart":
        restart()
    else:
        return status()
    return 0
