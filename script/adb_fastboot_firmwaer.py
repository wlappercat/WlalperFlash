"""
Wlap FlashTool shared ADB/Fastboot backend.
Backward-compatible with legacy main.py function names.
"""
from __future__ import annotations

import platform
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "infolog"
PARTITIONS_DIR = ROOT / "partitions"
LAST_OUTPUT = ""


def init() -> bool:
    """Create runtime directories without deleting existing user data."""
    for path in (
        LOG_DIR, PARTITIONS_DIR, PARTITIONS_DIR / "system",
        PARTITIONS_DIR / "recovery", PARTITIONS_DIR / "vbmeta",
        ROOT / "music", ROOT / "update",
    ):
        path.mkdir(parents=True, exist_ok=True)
    return True


def _tool_path(tool: str) -> str:
    if tool not in {"adb", "fastboot"}:
        raise ValueError(f"Unsupported Android tool: {tool}")
    candidates = []
    if platform.system() == "Windows":
        candidates += [
            ROOT / "platform-tools-windows" / "platform-tools" / f"{tool}.exe",
            ROOT / "platform-tools" / f"{tool}.exe",
        ]
    else:
        candidates += [
            ROOT / "platform-tools" / tool,
            ROOT / "platform-tools-linux" / tool,
        ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(tool)
    if found:
        return found
    raise FileNotFoundError(
        f"{tool} not found. Install Android SDK Platform-Tools or add it to PATH."
    )


def _write_log(name: str, content: str) -> None:
    init()
    (LOG_DIR / name).write_text(content or "", encoding="utf-8")


def run_process(
    tool: str,
    arguments: Iterable[str] = (),
    *,
    timeout: Optional[float] = 120,
    cwd: Optional[str | Path] = None,
) -> subprocess.CompletedProcess:
    """Run a tool without a shell; stdout and stderr are captured together."""
    global LAST_OUTPUT
    command = [_tool_path(tool), *[str(arg) for arg in arguments]]
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        LAST_OUTPUT = "\n".join(
            part for part in (result.stdout, result.stderr) if part
        ).strip()
    except subprocess.TimeoutExpired as exc:
        LAST_OUTPUT = f"Command timed out after {timeout}s."
        raise
    except OSError as exc:
        LAST_OUTPUT = str(exc)
        raise
    _write_log("last_command.txt", LAST_OUTPUT)
    return result


def _parse_adb_devices(output: str) -> list[dict]:
    devices = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of devices"):
            continue
        fields = line.split()
        if len(fields) >= 2 and fields[1] in {
            "device", "unauthorized", "offline", "recovery", "sideload"
        }:
            devices.append({
                "serial": fields[0], "state": fields[1], "mode": "adb"
            })
    return devices


def _parse_fastboot_devices(output: str) -> list[dict]:
    devices = []
    for line in output.splitlines():
        fields = line.split()
        if fields:
            devices.append({
                "serial": fields[0],
                "state": fields[1] if len(fields) > 1 else "fastboot",
                "mode": "fastboot",
            })
    return devices


def list_devices() -> list[dict]:
    """Return every detected device from ADB and Fastboot."""
    found = []
    for tool, parser in (
        ("adb", _parse_adb_devices),
        ("fastboot", _parse_fastboot_devices),
    ):
        try:
            result = run_process(tool, ["devices"], timeout=15)
            if result.returncode == 0:
                found.extend(parser(result.stdout + "\n" + result.stderr))
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            continue
    return found


def get_devices_adb():
    """Legacy API: first ADB serial, None if absent, False on tool error."""
    try:
        result = run_process("adb", ["devices"], timeout=15)
        if result.returncode:
            return False
        devices = _parse_adb_devices(result.stdout)
        return devices[0]["serial"] if devices else None
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return False


def get_devices_fastboot():
    """Legacy API: first Fastboot serial, None if absent, False on tool error."""
    try:
        result = run_process("fastboot", ["devices"], timeout=15)
        if result.returncode:
            return False
        devices = _parse_fastboot_devices(result.stdout)
        return devices[0]["serial"] if devices else None
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return False


def execute_terminal_command(command_line: str) -> tuple[int, str]:
    """
    Terminal entry point. Accepts adb/fastboot only.
    Auto-selects a sole connected device; with multiple devices, require -s.
    """
    try:
        parts = shlex.split(command_line, posix=(platform.system() != "Windows"))
        if not parts:
            return 0, ""
        tool = Path(parts[0]).name.lower()
        if tool.endswith(".exe"):
            tool = tool[:-4]
        if tool not in {"adb", "fastboot"}:
            return 2, "Only adb and fastboot commands are accepted."

        args = parts[1:]
        explicit_target = any(flag in args for flag in ("-s", "-d", "-e"))
        if args and args[0] != "devices" and not explicit_target:
            available = [
                item for item in list_devices()
                if item["mode"] == tool and item["state"] in {"device", "fastboot"}
            ]
            if len(available) == 1:
                args = ["-s", available[0]["serial"], *args]
            elif len(available) > 1:
                return 2, "Several devices found. Specify the target with -s SERIAL."

        result = run_process(tool, args, timeout=None)
        output = "\n".join(
            part for part in (result.stdout, result.stderr) if part
        ).strip()
        return result.returncode, output or f"Exit code: {result.returncode}"
    except (ValueError, FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def partitions_is_true(path, vendor_parti):
    """Legacy helper: return image names that exist in <path>/images."""
    image_dir = Path(path) / "images"
    return [name for name in vendor_parti if (image_dir / name).is_file()]


def _run_bool(tool: str, args: list[str], timeout=180, cwd=None) -> bool:
    try:
        return run_process(tool, args, timeout=timeout, cwd=cwd).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def reboot_phone(system: str, into: str = "system") -> bool:
    if system not in {"adb", "fastboot"}:
        return False
    args = ["reboot"] if into in {"", "system"} else ["reboot", into]
    return _run_bool(system, args, timeout=30)


def status_unlock():
    try:
        result = run_process("fastboot", ["getvar", "unlocked"], timeout=20)
        text = (result.stdout + "\n" + result.stderr).lower()
        match = re.search(r"unlocked\s*:\s*(yes|no|true|false)", text)
        if not match:
            return False
        return "yes" if match.group(1) in {"yes", "true"} else "no"
    except (OSError, subprocess.SubprocessError):
        return False


def get_slot():
    try:
        result = run_process("fastboot", ["getvar", "current-slot"], timeout=20)
        text = result.stdout + "\n" + result.stderr
        match = re.search(r"current-slot\s*:\s*([ab])", text, re.I)
        return match.group(1).lower() if match else False
    except (OSError, subprocess.SubprocessError):
        return False


def _flash(partition: str, image: str | Path, extra_args=()) -> bool:
    image_path = Path(image).expanduser().resolve()
    if not image_path.is_file() or not partition or any(c.isspace() for c in partition):
        _write_log("partition.txt", "Invalid partition name or image path.")
        return False
    success = _run_bool(
        "fastboot", [*extra_args, "flash", partition, str(image_path)], timeout=None
    )
    _write_log("partition.txt", LAST_OUTPUT)
    return success


def flash_partition(partition, file):
    return _flash(str(partition), file)


def flash_system(partition, file):
    return _flash(str(partition), file)


def flash_vbmeta(partition, file):
    # Standard fastboot only; no implicit OEM-specific commands.
    return _flash(str(partition), file)


def sideload(file):
    package = Path(file).expanduser().resolve()
    if not package.is_file() or package.suffix.lower() != ".zip":
        _write_log("partition.txt", "Select an existing ZIP package.")
        return False
    success = _run_bool("adb", ["sideload", str(package)], timeout=None)
    _write_log("partition.txt", LAST_OUTPUT)
    return success


def wipe_data():
    """Destructive operation: erase user data, then reboot to recovery."""
    if not _run_bool("fastboot", ["-w"], timeout=None):
        _write_log("partition.txt", LAST_OUTPUT)
        return False
    success = _run_bool("fastboot", ["reboot", "recovery"], timeout=60)
    _write_log("partition.txt", LAST_OUTPUT)
    return success


def delete_product():
    """Legacy product-partition helper retained for compatibility."""
    slot = get_slot()
    if slot not in {"a", "b"}:
        return False
    success = _run_bool(
        "fastboot", ["delete-logical-partition", f"product_{slot}"], timeout=60
    )
    _write_log("partition.txt", LAST_OUTPUT)
    return success


def flash_all(firmware_path):
    """Run a firmware package's flash_all script in its own directory."""
    folder = Path(firmware_path).expanduser().resolve()
    if not folder.is_dir():
        _write_log("partition.txt", "Firmware directory does not exist.")
        return False

    if platform.system() == "Windows":
        script = folder / "flash_all.bat"
        command = ["cmd", "/c", str(script)]
    else:
        script = folder / "flash_all.sh"
        command = ["bash", str(script)]

    if not script.is_file():
        _write_log("partition.txt", f"Missing script: {script.name}")
        return False

    try:
        result = subprocess.run(
            command, cwd=str(folder), text=True, encoding="utf-8",
            errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=None, check=False,
        )
        _write_log("partition.txt", result.stdout)
        return result.returncode == 0
    except OSError as exc:
        _write_log("partition.txt", str(exc))
        return False


def flash_partition_images(firmware_path, group):
    """Flash only the explicitly selected image files."""
    image_dir = Path(firmware_path).expanduser().resolve() / "images"
    if not image_dir.is_dir():
        _write_log("partition.txt", f"Images directory not found: {image_dir}")
        return False
    selected = list(dict.fromkeys(str(item) for item in group))
    if not selected:
        _write_log("partition.txt", "No partitions selected.")
        return False

    logs = []
    for filename in selected:
        image = image_dir / filename
        if not image.is_file():
            logs.append(f"SKIP: missing image {filename}")
            continue
        partition = "preloader" if filename.startswith("preloader") else image.stem
        try:
            result = run_process(
                "fastboot", ["flash", partition, str(image)], timeout=None
            )
            logs.append(f"$ fastboot flash {partition} {filename}")
            logs.extend([result.stdout, result.stderr])
            if result.returncode:
                _write_log("partition.txt", "\n".join(filter(None, logs)))
                return False
        except (OSError, subprocess.SubprocessError) as exc:
            logs.append(str(exc))
            _write_log("partition.txt", "\n".join(filter(None, logs)))
            return False

    _write_log("partition.txt", "\n".join(filter(None, logs)))
    return True
