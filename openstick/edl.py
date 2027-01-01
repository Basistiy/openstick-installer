"""Qualcomm EDL (Emergency Download / 9008 mode) and raw eMMC image engine."""

import contextlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

QUALCOMM_VID = 0x05C6
QUALCOMM_EDL_PID = 0x9008

_active_edl_processes: List[subprocess.Popen] = []


def _terminate_process(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """Terminate a child, escalating to kill if it does not exit in time."""
    if proc.poll() is not None:
        return
    with contextlib.suppress(Exception):
        proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(Exception):
            proc.kill()
            proc.wait(timeout=1)


def terminate_active_edl_processes() -> None:
    """Stop every EDL child started by this installer. Safe to call from a signal handler."""
    for proc in list(_active_edl_processes):
        _terminate_process(proc)


DEFAULT_CALIBRATION_PARTITIONS = ["fsc", "fsg", "modemst1", "modemst2", "persist", "sec"]
ALL_CALIBRATION_PARTITIONS = ["fsc", "fsg", "modem", "modemst1", "modemst2", "persist", "sec"]
DEFAULT_SANITIZE_PARTITIONS = ["fsc", "fsg", "modemst1", "modemst2", "persist", "sec", "misc", "ssd"]


# ---------------------------------------------------------------------------
# EDL Hardware Detection
# ---------------------------------------------------------------------------

def detect_edl_via_pyusb() -> bool:
    """Detect Qualcomm 9008 device using pyusb."""
    try:
        import usb.core
        dev = usb.core.find(idVendor=QUALCOMM_VID, idProduct=QUALCOMM_EDL_PID)
        return dev is not None
    except Exception:
        return False


def detect_edl_via_serial() -> bool:
    """Detect Qualcomm 9008 port using pyserial."""
    try:
        import serial.tools.list_ports
        for port in serial.tools.list_ports.comports():
            vid = getattr(port, "vid", None)
            pid = getattr(port, "pid", None)
            desc = (getattr(port, "description", "") or "").lower()
            hwid = (getattr(port, "hwid", "") or "").lower()
            if vid == QUALCOMM_VID and pid == QUALCOMM_EDL_PID:
                return True
            if "9008" in desc or "qdloader" in desc or "05c6:9008" in hwid:
                return True
    except Exception:
        pass
    return False


def detect_edl_via_system_profiler() -> bool:
    """Detect Qualcomm 9008 device on macOS using system_profiler."""
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(
            ["system_profiler", "SPUSBDataType"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        output = res.stdout.lower()
        if "0x05c6" in output and "0x9008" in output:
            return True
        if "qdloader" in output or ("qualcomm" in output and "9008" in output):
            return True
    except Exception:
        pass
    return False


def detect_edl_via_lsusb() -> bool:
    """Detect Qualcomm 9008 device on Linux using lsusb."""
    if not shutil.which("lsusb"):
        return False
    try:
        res = subprocess.run(["lsusb"], capture_output=True, text=True, timeout=5)
        output = res.stdout.lower()
        return "05c6:9008" in output or ("9008" in output and "qualcomm" in output)
    except Exception:
        return False


def has_edl_udev_rules() -> bool:
    """Return True if any udev rules file on Linux appears to configure 05c6:9008."""
    if not sys.platform.startswith("linux"):
        return True
    udev_dirs = [
        Path("/etc/udev/rules.d"),
        Path("/lib/udev/rules.d"),
        Path("/usr/lib/udev/rules.d"),
        Path("/run/udev/rules.d"),
    ]
    existing_dirs = [d for d in udev_dirs if d.is_dir()]
    if not existing_dirs:
        return True
    for d in existing_dirs:
        try:
            for rule_path in d.glob("*.rules"):
                try:
                    text = rule_path.read_text(encoding="utf-8", errors="ignore").lower()
                except OSError:
                    continue
                if "05c6" in text and "9008" in text:
                    return True
        except OSError:
            continue
    return False


def warn_if_missing_linux_udev_rules() -> None:
    """Warn the user on Linux if no udev rules for Qualcomm EDL (05c6:9008) are detected."""
    if not sys.platform.startswith("linux"):
        return
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return
    if not has_edl_udev_rules():
        rules_file = Path(__file__).resolve().parent.parent / "edl" / "Drivers" / "51-edl.rules"
        print("\n[!] Warning: No Linux udev rules for Qualcomm EDL (05c6:9008) were found.", file=sys.stderr)
        print("    Without udev rules, EDL backup/flashing may fail with permission denied.", file=sys.stderr)
        if rules_file.exists():
            print(
                f"    Fix: sudo cp \"{rules_file}\" /etc/udev/rules.d/ "
                "&& sudo udevadm control --reload-rules && sudo udevadm trigger\n",
                file=sys.stderr,
            )
        else:
            print(
                "    Fix: Add a udev rule for 05c6:9008 to /etc/udev/rules.d/51-edl.rules and reload udev.\n",
                file=sys.stderr,
            )


def print_linux_udev_fix() -> None:
    """Print clear instructions for fixing Linux udev permissions for Qualcomm EDL (05c6:9008)."""
    rules_file = Path(__file__).resolve().parent.parent / "edl" / "Drivers" / "51-edl.rules"
    print("\n" + "=" * 70, file=sys.stderr)
    print("[!] LINUX USB PERMISSION DENIED (udev rules required)", file=sys.stderr)
    print("=" * 70, file=sys.stderr)
    print("Your user account does not have permission to access the Qualcomm 9008", file=sys.stderr)
    print("EDL USB device (05c6:9008). Without udev rules, 'edl' cannot open the", file=sys.stderr)
    print("device and will wait indefinitely.", file=sys.stderr)
    print("\nTo fix this, run the following commands in a terminal:", file=sys.stderr)
    if rules_file.exists():
        print(f"  sudo cp \"{rules_file}\" /etc/udev/rules.d/", file=sys.stderr)
    else:
        print(
            "  echo 'SUBSYSTEM==\"usb\", ATTRS{idVendor}==\"05c6\", "
            "ATTRS{idProduct}==\"9008\", MODE=\"0666\", TAG+=\"uaccess\"' "
            "| sudo tee /etc/udev/rules.d/51-edl.rules",
            file=sys.stderr,
        )
    print("  sudo udevadm control --reload-rules", file=sys.stderr)
    print("  sudo udevadm trigger", file=sys.stderr)
    print("\nThen unplug and re-plug the USB stick (if needed) and retry.", file=sys.stderr)
    print("=" * 70 + "\n", file=sys.stderr)


def check_edl_usb_permissions() -> bool:
    """
    Verify on Linux that the current user can access a connected Qualcomm 9008 EDL device.
    Returns True if access is permitted (or not on Linux / running as root / no device found).
    Returns False and prints udev fix instructions if a connected 9008 device is inaccessible.
    """
    if not sys.platform.startswith("linux"):
        return True
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return True

    try:
        import usb.core
        dev = usb.core.find(idVendor=QUALCOMM_VID, idProduct=QUALCOMM_EDL_PID)
    except Exception:
        return True

    if dev is None:
        return True

    bus = getattr(dev, "bus", None)
    address = getattr(dev, "address", None)
    if isinstance(bus, int) and isinstance(address, int):
        dev_node = Path(f"/dev/bus/usb/{bus:03d}/{address:03d}")
        if dev_node.exists():
            if not os.access(dev_node, os.R_OK | os.W_OK):
                print_linux_udev_fix()
                return False
            return True

    # Fallback: probe active configuration via pyusb (same call bkerler/edl makes)
    try:
        dev.get_active_configuration()
    except Exception as e:
        err_no = getattr(e, "errno", None)
        err_str = str(e).lower()
        if err_no == 13 or "permission" in err_str or "access" in err_str:
            print_linux_udev_fix()
            return False

    return True


def is_edl_connected() -> bool:
    """Cross-platform detection for Qualcomm HS-USB QDLoader 9008 mode."""
    return (
        detect_edl_via_pyusb()
        or detect_edl_via_serial()
        or detect_edl_via_system_profiler()
        or detect_edl_via_lsusb()
    )


def wait_for_edl(timeout: int = 30, dry_run: bool = False) -> bool:
    """Poll for Qualcomm 9008 device until timeout seconds elapsed."""
    if dry_run:
        print("[DRY-RUN] Simulating EDL mode detection (Qualcomm 9008)...")
        time.sleep(1)
        return True

    print(f"[*] Waiting for Qualcomm EDL 9008 device (timeout: {timeout}s)...")
    start = time.time()
    while time.time() - start < timeout:
        if is_edl_connected():
            print("[+] Qualcomm 9008 EDL device detected!")
            return True
        time.sleep(1)
        print(".", end="", flush=True)
    print("\n[-] Timed out waiting for EDL device.")
    return False


# ---------------------------------------------------------------------------
# EDL Runner & Loaders
# ---------------------------------------------------------------------------

def find_edl_runner() -> Optional[List[str]]:
    """
    Find the command to execute bkerler/edl tool.
    Checks:
    1. 'edl' binary in PATH
    2. Current Python module 'python -m edl'
    3. Cloned/local './edl/edl.py'
    """
    # 1. System PATH
    if shutil.which("edl"):
        return ["edl"]

    # 2. Python module
    try:
        res = subprocess.run(
            [sys.executable, "-m", "edl", "--help"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 or "Qualcomm" in res.stdout or "Qualcomm" in res.stderr:
            return [sys.executable, "-m", "edl"]
    except Exception:
        pass

    # 3. Local script in repo
    local_edl = Path(__file__).resolve().parent.parent / "edl" / "edl.py"
    if local_edl.exists():
        return [sys.executable, str(local_edl)]

    return None


def resolve_loader(device_loader: Optional[str] = None) -> Optional[Path]:
    """Find appropriate MSM8916 firehose programmer binary if available."""
    loaders_dir = Path(__file__).resolve().parent.parent / "loaders"
    if not loaders_dir.exists():
        try:
            loaders_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    if device_loader:
        candidate = loaders_dir / device_loader
        if candidate.exists():
            return candidate

    default_loader = loaders_dir / "prog_emmc_firehose_8916.mbn"
    if default_loader.exists():
        return default_loader

    # Fallback: check edl/Loaders/ for MSM8916 compatible loader
    repo_root = Path(__file__).resolve().parent.parent
    edl_loaders = repo_root / "edl" / "Loaders"
    if edl_loaders.is_dir():
        # Known generic MSM8916 firehose programmer in bkerler/Loaders
        candidate_paths = [
            edl_loaders / "lenovo_motorola" / "007050e100000000_99c8c13e374c34d8_fhprg_peek.bin",
            edl_loaders / "xiaomi" / "prog_emmc_firehose_8916_gucci_peek.mbn",
        ]
        for c in candidate_paths:
            if c.exists():
                try:
                    shutil.copy2(c, default_loader)
                    return default_loader
                except Exception:
                    return c

        for c in edl_loaders.rglob("*007050e1*00000000*"):
            if c.is_file():
                try:
                    shutil.copy2(c, default_loader)
                    return default_loader
                except Exception:
                    return c

    return None


def run_edl_command(args: List[str], loader: Optional[Path] = None, dry_run: bool = False, timeout: int = 1800) -> bool:
    """Execute an arbitrary edl command with loader, eMMC memory flag, and PYTHONPATH configured."""
    if dry_run:
        print(f"[DRY-RUN] Simulating EDL command: edl {' '.join(args)}")
        return True

    if not check_edl_usb_permissions():
        return False

    edl_cmd = find_edl_runner()
    if not edl_cmd:
        print("[-] EDL tool (bkerler/edl) not found.", file=sys.stderr)
        return False

    cmd = list(edl_cmd)
    if len(cmd) >= 1 and Path(cmd[0]).stem.lower().startswith("python"):
        if "-X" not in cmd:
            cmd[1:1] = ["-X", "utf8"]
    cmd.extend(list(args))
    storage_cmds = {
        "printgpt", "gpt", "r", "rl", "rf", "rs",
        "w", "wl", "wf", "ws", "e", "es", "ep",
        "footer", "getstorageinfo", "getactiveslot", "modules", "qfil",
    }
    if args and args[0] in storage_cmds and not any(a.startswith("--memory=") for a in cmd):
        cmd.append("--memory=eMMC")
    if loader and loader.exists() and not any(a.startswith("--loader=") for a in cmd):
        cmd.append(f"--loader={loader}")

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    edl_dir = Path(__file__).resolve().parent.parent / "edl"
    if edl_dir.exists():
        env["PYTHONPATH"] = str(edl_dir) + os.pathsep + env.get("PYTHONPATH", "")

    stop_event = threading.Event()
    drew_progress = [False]
    start_time = time.time()

    def _edl_spinner() -> None:
        if stop_event.wait(0.2):
            return
        frames = ["|", "/", "-", "\\"]
        idx = 0
        while not stop_event.is_set():
            elapsed = time.time() - start_time
            mins, secs = divmod(int(elapsed), 60)
            frame = frames[idx % len(frames)]
            idx += 1
            sys.stdout.write(f"\r      [{frame}] EDL operation in progress... {mins:02d}:{secs:02d} elapsed")
            sys.stdout.flush()
            drew_progress[0] = True
            stop_event.wait(0.2)

    worker = threading.Thread(target=_edl_spinner, daemon=True)
    worker.start()

    is_reset_cmd = bool(args and args[0] == "reset")
    cmd_timeout = 10 if is_reset_cmd else timeout

    def _stop_spinner() -> None:
        stop_event.set()
        worker.join()
        if drew_progress[0]:
            sys.stdout.write("\r" + " " * 70 + "\r")
            sys.stdout.flush()
            drew_progress[0] = False

    try:
        proc = subprocess.Popen(
            cmd,
            env=env,
            cwd=str(edl_dir) if edl_dir.exists() else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as e:
        _stop_spinner()
        print(f"[-] EDL execution error: {e}", file=sys.stderr)
        return False

    _active_edl_processes.append(proc)
    permission_error_event = threading.Event()
    is_real_pipe = hasattr(proc.stdout, "readline") and hasattr(proc.stderr, "readline")
    stdout_lines: List[str] = []
    stderr_lines: List[str] = []
    reader_threads: List[threading.Thread] = []

    def _drain_stream(stream, sink: List[str]) -> None:
        try:
            for line in iter(stream.readline, ""):
                sink.append(line)
                if "Permission denied accessing" in line:
                    permission_error_event.set()
                    _terminate_process(proc)
        except Exception:
            pass

    try:
        if is_real_pipe:
            for stream, sink in ((proc.stdout, stdout_lines), (proc.stderr, stderr_lines)):
                t = threading.Thread(target=_drain_stream, args=(stream, sink), daemon=True)
                t.start()
                reader_threads.append(t)
            proc.wait(timeout=cmd_timeout)
            for t in reader_threads:
                t.join(timeout=2)
            stdout = "".join(stdout_lines)
            stderr = "".join(stderr_lines)
        else:
            stdout, stderr = proc.communicate(timeout=cmd_timeout)
    except subprocess.TimeoutExpired:
        _terminate_process(proc)
        if is_real_pipe:
            for t in reader_threads:
                t.join(timeout=2)
            stdout = "".join(stdout_lines)
            stderr = "".join(stderr_lines)
        else:
            try:
                stdout, stderr = proc.communicate()
            except Exception:
                stdout, stderr = "", ""
        _stop_spinner()
        if is_reset_cmd and not is_edl_connected():
            return True
        tail_lines = (stdout or "").strip().splitlines()[-25:]
        if tail_lines:
            print("[-] EDL output before timeout:", file=sys.stderr)
            for line in tail_lines:
                print(f"    {line}", file=sys.stderr)
        print("[-] EDL command timed out.", file=sys.stderr)
        return False
    except Exception as e:
        _stop_spinner()
        if is_reset_cmd and not is_edl_connected():
            return True
        print(f"[-] EDL execution error: {e}", file=sys.stderr)
        return False
    finally:
        # Also runs on Ctrl-C/SIGTERM, so the child never keeps the stick in Firehose mode.
        _terminate_process(proc)
        _stop_spinner()
        with contextlib.suppress(ValueError):
            _active_edl_processes.remove(proc)

    res = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)

    if is_reset_cmd:
        if res.returncode == 0 or not is_edl_connected():
            return True

    combined_out = (res.stdout or "") + "\n" + (res.stderr or "")
    fatal_markers = [
        "Error: Couldn't detect partition",
        "Error writing ",
        "Error on writing ",
        "No suitable loader found",
        "Connection detected, quiting",
        "Error on sahara handshake",
    ]
    if res.returncode == 0 and not any(m in combined_out for m in fatal_markers):
        for line in (res.stdout or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("Wrote ") or stripped.startswith("Saved "):
                print(f"      {stripped}")
        return True
    else:
        err_msg = res.stderr.strip() or res.stdout.strip()
        if (
            "NotImplementedError" in combined_out
            or "Operation not supported" in combined_out
            or "libusb_win32" in combined_out
        ):
            print("\n" + "=" * 70, file=sys.stderr)
            print("[!] WINDOWS USB DRIVER CONFLICT DETECTED (Zadig required)", file=sys.stderr)
            print("=" * 70, file=sys.stderr)
            print("PyUSB / libusb cannot communicate directly with the Qualcomm 9008 stick", file=sys.stderr)
            print("because Windows is using the default Qualcomm serial/COM driver.", file=sys.stderr)
            print("\nTo fix this in 1 minute:", file=sys.stderr)
            print("  1. Download Zadig: https://zadig.akeo.ie", file=sys.stderr)
            print("  2. Open Zadig (Run as Administrator)", file=sys.stderr)
            print("  3. In top menu, select 'Options' -> check 'List All Devices'", file=sys.stderr)
            print("  4. In the dropdown, select 'QUSB_BULK' or 'Qualcomm HS-USB QDLoader 9008'", file=sys.stderr)
            print("     (Verify USB ID: 05C6 9008)", file=sys.stderr)
            print("  5. In the target driver selector (right of arrow), select 'WinUSB' (or 'libusb-win32')", file=sys.stderr)
            print("  6. Click 'Replace Driver' (or 'Install Driver')", file=sys.stderr)
            print("  7. Unplug the stick, plug it back in, and rerun run.bat", file=sys.stderr)
            print("=" * 70 + "\n", file=sys.stderr)
        elif (
            "No backend available" in combined_out
            or "NoBackendError" in combined_out
        ):
            print("\n" + "=" * 70, file=sys.stderr)
            print("[!] LIBUSB BACKEND MISSING (Windows)", file=sys.stderr)
            print("=" * 70, file=sys.stderr)
            print("PyUSB cannot find a valid libusb-1.0 DLL backend on your system.", file=sys.stderr)
            print("Please ensure 'libusb' is installed in your Python environment: pip install libusb", file=sys.stderr)
            print("=" * 70 + "\n", file=sys.stderr)
        elif (
            "Permission denied accessing" in combined_out
            or "update udev rules" in combined_out
        ):
            print_linux_udev_fix()
        elif (
            "Mode detected: error" in combined_out
            or "Error on sahara handshake" in combined_out
            or ("Connection detected, quiting" in combined_out and "Mode detected" in combined_out)
        ):
            print("\n" + "=" * 70, file=sys.stderr)
            print("[!] QUALCOMM FIREHOSE / SAHARA HANDSHAKE ERROR DETECTED", file=sys.stderr)
            print("=" * 70, file=sys.stderr)
            print("The device is still executing the Firehose programmer in RAM from a previous", file=sys.stderr)
            print("operation or interrupted step, and is no longer responding to Sahara handshake.", file=sys.stderr)
            print("\nTo fix this:", file=sys.stderr)
            print("  1. Unplug the USB stick from your computer.", file=sys.stderr)
            print("  2. Hold down the physical reset/recovery button while plugging it back in.", file=sys.stderr)
            print("  3. Release the button after 3 seconds (device enters clean 9008 EDL).", file=sys.stderr)
            print("=" * 70 + "\n", file=sys.stderr)
        else:
            print(f"[-] EDL command failed: {err_msg}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Raw Image GPT Parsing, Sanitization & Injection
# ---------------------------------------------------------------------------

def parse_gpt_from_raw_image(image_path: Path) -> Dict[str, Dict]:
    """
    Parse standard GPT partition table from the beginning of a raw eMMC image.
    Returns mapping of partition_name -> partition_dict, plus '__metadata__'.
    """
    if not image_path.exists():
        raise FileNotFoundError(f"Raw image file not found: {image_path}")

    with open(image_path, "rb") as f:
        # Sector 0 is Protective MBR (512 bytes)
        # Sector 1 is Primary GPT Header at offset 512
        f.seek(512)
        gpt_header_raw = f.read(512)
        if len(gpt_header_raw) < 92:
            raise ValueError("File is too small to contain a valid GPT header.")

        signature = gpt_header_raw[0:8]
        if signature != b"EFI PART":
            raise ValueError(f"Invalid GPT signature: {signature!r} (expected b'EFI PART').")

        # Unpack GPT Header fields
        # Format: < 8s 4s I I 4x Q Q Q Q 16s Q I I (88 bytes)
        fields = struct.unpack("<8s4sII4xQQQQ16sQII", gpt_header_raw[:88])
        # fields:
        # 0: sig, 1: rev, 2: hdr_size, 3: crc, 4: curr_lba, 5: backup_lba,
        # 6: first_usable, 7: last_usable, 8: disk_guid, 9: part_entry_lba,
        # 10: num_part_entries, 11: part_entry_size
        current_lba = fields[4]
        backup_lba = fields[5]
        first_usable_lba = fields[6]
        last_usable_lba = fields[7]
        part_entry_lba = fields[9]
        num_part_entries = fields[10]
        part_entry_size = fields[11]

        partitions: Dict[str, Dict] = {
            "__metadata__": {
                "current_lba": current_lba,
                "backup_lba": backup_lba,
                "first_usable_lba": first_usable_lba,
                "last_usable_lba": last_usable_lba,
                "num_part_entries": num_part_entries,
                "part_entry_size": part_entry_size,
                "total_sectors": backup_lba + 1,
                "total_bytes": (backup_lba + 1) * 512,
            }
        }

        # Seek to Partition Entries Array (typically LBA 2 -> offset 1024)
        entry_offset = part_entry_lba * 512
        f.seek(entry_offset)
        entries_data = f.read(num_part_entries * part_entry_size)

        for i in range(num_part_entries):
            entry_bytes = entries_data[i * part_entry_size : (i + 1) * part_entry_size]
            if len(entry_bytes) < 128:
                break

            type_guid = entry_bytes[0:16]
            if type_guid == b"\x00" * 16:
                continue  # Unused partition entry

            unique_guid = entry_bytes[16:32]
            starting_lba, ending_lba, attributes = struct.unpack("<QQQ", entry_bytes[32:56])
            raw_name = entry_bytes[56:128]
            name = raw_name.decode("utf-16le", errors="ignore").split("\x00")[0].strip()

            if not name or ending_lba < starting_lba:
                continue

            num_sectors = ending_lba - starting_lba + 1
            byte_offset = starting_lba * 512
            byte_size = num_sectors * 512

            partitions[name] = {
                "label": name,
                "start_sector": starting_lba,
                "end_sector": ending_lba,
                "num_sectors": num_sectors,
                "byte_offset": byte_offset,
                "byte_size": byte_size,
                "type_guid": type_guid.hex(),
                "unique_guid": unique_guid.hex(),
            }

        return partitions


def _image_matches_gpt_size(image_path: Path) -> Tuple[bool, str]:
    """A raw dump is only complete when its file size matches the GPT's declared total."""
    try:
        gpt = parse_gpt_from_raw_image(image_path)
    except Exception as e:
        return False, f"could not parse GPT header: {e}"
    declared = gpt.get("__metadata__", {}).get("total_bytes", 0)
    if declared <= 0:
        return False, "GPT header declares no total size"
    actual = image_path.stat().st_size
    if actual != declared:
        return False, f"image is {actual} bytes but the GPT declares {declared} bytes (truncated or padded)"
    return True, ""


def _discard_incomplete_backup(backup_dir: Path) -> None:
    """Remove a partial dump and its sidecars so they cannot be mistaken for a valid backup."""
    with contextlib.suppress(OSError):
        (backup_dir / "full_emmc.bin").unlink(missing_ok=True)
    calib = backup_dir / "calibration"
    if calib.is_dir():
        for child in calib.iterdir():
            if child.is_file():
                with contextlib.suppress(OSError):
                    child.unlink()


def _validate_extracted_sidecars(image_path: Path, calibration_dir: Path) -> Tuple[bool, str]:
    """Refuse sidecars that are missing, empty, or shorter than their GPT partition slot."""
    try:
        gpt = parse_gpt_from_raw_image(image_path)
    except Exception as e:
        return False, f"could not parse GPT header: {e}"
    for part_name in ALL_CALIBRATION_PARTITIONS:
        if part_name not in gpt:
            continue
        sidecar = calibration_dir / f"{part_name}.bin"
        if not sidecar.is_file():
            return False, f"missing calibration sidecar {sidecar.name}"
        expected = gpt[part_name]["byte_size"]
        actual = sidecar.stat().st_size
        if actual != expected:
            return False, f"{sidecar.name} is {actual} bytes but its GPT slot is {expected} bytes"
        if part_name != "fsc" and not _is_file_non_zero(sidecar):
            return False, f"{sidecar.name} is empty or all zeros"
    return True, ""


def _extract_verified_sidecars(image_path: Path, calibration_dir: Path) -> Tuple[bool, str]:
    """A dump may only feed calibration reuse once it is complete and its sidecars are usable."""
    complete, reason = _image_matches_gpt_size(image_path)
    if not complete:
        return False, reason
    if not extract_partitions_from_raw_image(image_path, calibration_dir):
        return False, "calibration sidecars could not be extracted"
    return _validate_extracted_sidecars(image_path, calibration_dir)


def extract_partitions_from_raw_image(
    image_path: Path,
    output_dir: Path,
    partitions: Optional[List[str]] = None,
) -> bool:
    """
    Extract designated partitions from a raw eMMC image into individual .bin files.
    """
    if partitions is None:
        partitions = ALL_CALIBRATION_PARTITIONS

    try:
        gpt = parse_gpt_from_raw_image(image_path)
    except Exception as e:
        print(f"[-] GPT parse error for {image_path}: {e}", file=sys.stderr)
        return False

    # Read everything before writing, so a truncated dump leaves no short sidecars behind.
    extracted: Dict[str, bytes] = {}
    with open(image_path, "rb") as f:
        for part_name in partitions:
            if part_name not in gpt:
                continue
            info = gpt[part_name]
            f.seek(info["byte_offset"])
            data = f.read(info["byte_size"])
            if len(data) != info["byte_size"]:
                print(
                    f"[-] Truncated image: {part_name} needs {info['byte_size']} bytes, got {len(data)}.",
                    file=sys.stderr,
                )
                return False
            extracted[part_name] = data

    output_dir.mkdir(parents=True, exist_ok=True)
    for part_name, data in extracted.items():
        (output_dir / f"{part_name}.bin").write_bytes(data)

    return True


def sanitize_raw_image(
    image_path: Path,
    wipe_partitions: Optional[List[str]] = None,
    clean_rootfs: bool = True,
    dry_run: bool = False,
) -> Tuple[bool, List[Dict]]:
    """
    Wipe unique IMEI, radio calibration, and user data in-place by writing 0x00 bytes.
    Also cleans sensitive rootfs files (.bash_history, ssh known_hosts, logs).
    Makes a raw eMMC dump safe to distribute publicly.
    """
    if dry_run:
        print(f"[DRY-RUN] Simulating sanitization of {image_path.name}...")
        return True, [{"partition": p, "start_sector": 0, "num_sectors": 100, "byte_size": 51200} for p in (wipe_partitions or DEFAULT_SANITIZE_PARTITIONS)]

    if wipe_partitions is None:
        wipe_partitions = DEFAULT_SANITIZE_PARTITIONS

    gpt = parse_gpt_from_raw_image(image_path)
    wiped_summary = []
    chunk_size = 1024 * 1024  # 1 MB chunks
    zero_chunk = b"\x00" * chunk_size

    with open(image_path, "r+b") as f:
        for part_name in wipe_partitions:
            if part_name not in gpt:
                continue
            info = gpt[part_name]
            offset = info["byte_offset"]
            size = info["byte_size"]

            f.seek(offset)
            remaining = size
            while remaining > 0:
                write_size = min(remaining, chunk_size)
                if write_size == chunk_size:
                    f.write(zero_chunk)
                else:
                    f.write(b"\x00" * write_size)
                remaining -= write_size

            wiped_summary.append({
                "partition": part_name,
                "start_sector": info["start_sector"],
                "num_sectors": info["num_sectors"],
                "byte_size": size,
            })

        f.flush()

    # Pass 2: Clean rootfs sensitive files (logs, history) and ensure led-test is installed
    if clean_rootfs:
        clean_rootfs_sensitive_data(image_path, inject_led_test=True, dry_run=dry_run)

    return True, wiped_summary


def find_debugfs() -> Optional[Path]:
    """Find e2fsprogs debugfs binary across platforms."""
    candidates = [
        shutil.which("debugfs"),
        "/opt/homebrew/opt/e2fsprogs/sbin/debugfs",
        "/opt/homebrew/sbin/debugfs",
        "/usr/local/opt/e2fsprogs/sbin/debugfs",
        "/usr/local/sbin/debugfs",
        "/usr/sbin/debugfs",
        "/sbin/debugfs",
    ]
    for c in candidates:
        if c:
            p = Path(c)
            if p.is_file() and os.access(p, os.X_OK):
                return p
    return None


SSH_HOST_KEY_FILES = [
    "/etc/ssh/ssh_host_ecdsa_key",
    "/etc/ssh/ssh_host_ecdsa_key.pub",
    "/etc/ssh/ssh_host_ed25519_key",
    "/etc/ssh/ssh_host_ed25519_key.pub",
    "/etc/ssh/ssh_host_rsa_key",
    "/etc/ssh/ssh_host_rsa_key.pub",
    "/etc/ssh/ssh_host_dsa_key",
    "/etc/ssh/ssh_host_dsa_key.pub",
]

# Generated on the device. Shared between sticks they give every stick the same identity (journal,
# DHCPv6 DUID, stable IPv6 addresses). Each one is made again when it is missing.
MACHINE_IDENTITY_FILES = [
    "/etc/machine-id",
    "/var/lib/dbus/machine-id",
    "/var/lib/NetworkManager/secret_key",
    "/var/lib/systemd/credential.secret",
    "/var/lib/systemd/random-seed",
]

SSH_CHECK_HOSTKEYS_SERVICE_CONTENT = """[Unit]
Description=Regenerate SSH host keys if they're missing
PartOf=ssh.service
Before=ssh.service sshd.service sshd@.service

ConditionPathExists=|!/etc/ssh/ssh_host_ecdsa_key
ConditionPathExists=|!/etc/ssh/ssh_host_ecdsa_key.pub
ConditionPathExists=|!/etc/ssh/ssh_host_ed25519_key
ConditionPathExists=|!/etc/ssh/ssh_host_ed25519_key.pub
ConditionPathExists=|!/etc/ssh/ssh_host_rsa_key
ConditionPathExists=|!/etc/ssh/ssh_host_rsa_key.pub

[Service]
Type=oneshot
ExecStart=/usr/bin/ssh-keygen -A
StandardOutput=journal

[Install]
WantedBy=ssh.service sshd.service
"""


def clean_rootfs_sensitive_data(
    image_path: Path,
    inject_led_test: bool = True,
    inject_ssh_hostkey_service: bool = True,
    dry_run: bool = False,
) -> Tuple[bool, List[str]]:
    """
    Remove sensitive user and host artifacts (.bash_history, user SSH keys,
    SSH host keys, machine identity, logs) directly from the ext4 rootfs partition inside a raw eMMC
    image using debugfs. Also installs ssh-check-hostkeys.service to regenerate
    SSH host keys on first boot and ensures /usr/local/bin/led-test is injected.
    """
    if dry_run:
        print(f"[DRY-RUN] Simulating rootfs sensitive data cleanup on {image_path.name}...")
        return True, [
            "(dry-run) sensitive files cleaned",
            "(dry-run) ssh-check-hostkeys.service injected",
            "(dry-run) led-test injected",
        ]

    try:
        gpt = parse_gpt_from_raw_image(image_path)
    except Exception as e:
        print(f"[-] Cannot parse GPT for rootfs cleanup: {e}", file=sys.stderr)
        return False, []

    rootfs_info = gpt.get("rootfs") or gpt.get("userdata")
    if not rootfs_info:
        return True, []

    offset = rootfs_info["byte_offset"]
    # Check if partition contains valid ext4 superblock magic (0xef53 at offset 1024 + 0x38)
    try:
        with open(image_path, "rb") as f:
            f.seek(offset + 1080)
            magic = f.read(2)
            if magic != b"\x53\xef":
                return True, []
    except Exception:
        return True, []

    debugfs_bin = find_debugfs()
    if not debugfs_bin:
        print("[!] Warning: debugfs (e2fsprogs) not found. Skipping offline rootfs cleanup.", file=sys.stderr)
        return False, []

    cleaned_items = []
    debugfs_target = f"{image_path}?offset={offset}"

    files_to_remove = [
        "/home/user/.bash_history",
        "/root/.bash_history",
        "/home/user/.ssh/known_hosts",
        "/home/user/.ssh/known_hosts.old",
        "/root/.ssh/known_hosts",
        "/root/.ssh/known_hosts.old",
        "/home/user/.ssh/authorized_keys",
        "/root/.ssh/authorized_keys",
        "/home/user/.ssh/id_ed25519",
        "/home/user/.ssh/id_ed25519.pub",
        "/home/user/.ssh/id_rsa",
        "/home/user/.ssh/id_rsa.pub",
        "/root/.ssh/id_ed25519",
        "/root/.ssh/id_ed25519.pub",
        "/root/.ssh/id_rsa",
        "/root/.ssh/id_rsa.pub",
        *SSH_HOST_KEY_FILES,
        *MACHINE_IDENTITY_FILES,
        "/var/log/wtmp",
        "/var/log/wtmp.db",
        "/var/log/btmp",
        "/var/log/lastlog",
        "/var/log/auth.log",
        "/var/log/syslog",
        "/var/log/messages",
    ]

    # Discover any additional /etc/ssh/ssh_host_* files dynamically
    try:
        ls_ssh = subprocess.run(
            [str(debugfs_bin), "-R", "ls -p /etc/ssh", debugfs_target],
            capture_output=True,
            text=True,
            timeout=15,
        )
        for line in (ls_ssh.stdout or "").splitlines():
            parts = line.strip().strip("/").split("/")
            if len(parts) >= 5:
                mode_str, entry_name = parts[1], parts[4]
                if entry_name.startswith("ssh_host_") and not mode_str.startswith("04"):
                    candidate = f"/etc/ssh/{entry_name}"
                    if candidate not in files_to_remove:
                        files_to_remove.append(candidate)
    except Exception:
        pass

    dirs_to_remove = []

    # Also discover and remove systemd binary journal files (/var/log/journal/<machine-id>/*.journal*)
    # which can otherwise retain ModemManager IMEI and session logs.
    try:
        ls_journal = subprocess.run(
            [str(debugfs_bin), "-R", "ls -p /var/log/journal", debugfs_target],
            capture_output=True,
            text=True,
            timeout=15,
        )
        for line in (ls_journal.stdout or "").splitlines():
            parts = line.strip().strip("/").split("/")
            if len(parts) >= 5:
                mode_str, entry_name = parts[1], parts[4]
                if entry_name in ("", ".", ".."):
                    continue
                if mode_str.startswith("04"):
                    sub_ls = subprocess.run(
                        [str(debugfs_bin), "-R", f"ls -p /var/log/journal/{entry_name}", debugfs_target],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    for sub_line in (sub_ls.stdout or "").splitlines():
                        sub_parts = sub_line.strip().strip("/").split("/")
                        if len(sub_parts) >= 5:
                            sub_mode, sub_name = sub_parts[1], sub_parts[4]
                            if sub_name not in ("", ".", "..") and not sub_mode.startswith("04"):
                                files_to_remove.append(f"/var/log/journal/{entry_name}/{sub_name}")
                    # Named after the old machine-id
                    dirs_to_remove.append(f"/var/log/journal/{entry_name}")
                else:
                    files_to_remove.append(f"/var/log/journal/{entry_name}")
    except Exception:
        pass

    rm_commands = [f"rm {f}" for f in files_to_remove] + [f"rmdir {d}" for d in dirs_to_remove]
    cleaned_items.extend(files_to_remove)

    try:
        # Step 1: Unlink sensitive files via debugfs cleanly
        subprocess.run(
            [str(debugfs_bin), "-w", debugfs_target],
            input="\n".join(rm_commands) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )

        # An empty /etc/machine-id, not a missing one: systemd fills it in at the next boot, but does not
        # treat that boot as a first boot, which would enable every unit its presets allow. The D-Bus copy
        # becomes a link, because systemd takes the ID from that file when /etc/machine-id is empty.
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_file = Path(tmpdir) / "machine-id"
            empty_file.touch()
            machine_id_cmds = [
                f'write "{empty_file}" /etc/machine-id',
                "set_inode_field /etc/machine-id mode 0100444",
                "set_inode_field /etc/machine-id uid 0",
                "set_inode_field /etc/machine-id gid 0",
                "symlink /var/lib/dbus/machine-id /etc/machine-id",
            ]
            subprocess.run(
                [str(debugfs_bin), "-w", debugfs_target],
                input="\n".join(machine_id_cmds) + "\n",
                capture_output=True,
                text=True,
                timeout=60,
            )

        # Step 2: Inject ssh-check-hostkeys.service to regenerate SSH host keys on first boot
        if inject_ssh_hostkey_service:
            with tempfile.TemporaryDirectory() as tmpdir:
                unit_file = Path(tmpdir) / "ssh-check-hostkeys.service"
                unit_file.write_text(SSH_CHECK_HOSTKEYS_SERVICE_CONTENT, encoding="utf-8")
                unit_dest = "/etc/systemd/system/ssh-check-hostkeys.service"
                ssh_want = "/etc/systemd/system/ssh.service.wants/ssh-check-hostkeys.service"
                sshd_want = "/etc/systemd/system/sshd.service.wants/ssh-check-hostkeys.service"
                hostkey_cmds = [
                    "mkdir /etc",
                    "mkdir /etc/systemd",
                    "mkdir /etc/systemd/system",
                    "mkdir /etc/systemd/system/ssh.service.wants",
                    "mkdir /etc/systemd/system/sshd.service.wants",
                    f"rm {unit_dest}",
                    f"write {unit_file} {unit_dest}",
                    f"set_inode_field {unit_dest} mode 0100644",
                    f"set_inode_field {unit_dest} uid 0",
                    f"set_inode_field {unit_dest} gid 0",
                    f"rm {ssh_want}",
                    f"symlink {ssh_want} {unit_dest}",
                    f"rm {sshd_want}",
                    f"symlink {sshd_want} {unit_dest}",
                ]
                subprocess.run(
                    [str(debugfs_bin), "-w", debugfs_target],
                    input="\n".join(hostkey_cmds) + "\n",
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                cleaned_items.append(f"{unit_dest} (injected)")

        # Step 3: Inject /usr/local/bin/led-test if requested
        if inject_led_test:
            repo_root = Path(__file__).resolve().parent.parent
            led_test_script = repo_root / "openstick" / "scripts" / "led-test"
            if led_test_script.exists():
                inject_cmds = [
                    "rm /usr/local/bin/led-test",
                    f"write {led_test_script} /usr/local/bin/led-test",
                    "set_inode_field /usr/local/bin/led-test mode 0100755",
                    "set_inode_field /usr/local/bin/led-test uid 0",
                    "set_inode_field /usr/local/bin/led-test gid 0",
                ]
                subprocess.run(
                    [str(debugfs_bin), "-w", debugfs_target],
                    input="\n".join(inject_cmds) + "\n",
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                cleaned_items.append("/usr/local/bin/led-test (injected)")

        return True, cleaned_items
    except Exception as e:
        print(f"[-] Error executing debugfs rootfs cleanup: {e}", file=sys.stderr)
        return False, []


def compress_raw_image_to_zip(
    image_path: Path,
    output_zip: Path,
    dry_run: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    Compress a raw eMMC image (full_emmc.bin) into a zip archive with deflate compression
    and return (success, sha256_hash).
    """
    if dry_run:
        print(f"[DRY-RUN] Simulating compression of {image_path.name} to {output_zip.name}...")
        output_zip.parent.mkdir(parents=True, exist_ok=True)
        output_zip.write_bytes(b"PKmockzip")
        sha_file = output_zip.with_suffix(".zip.sha256")
        sha_file.write_text(f"mocksha256  {output_zip.name}\n")
        return True, "mocksha256"

    import hashlib
    import zipfile

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    temp_zip = output_zip.with_suffix(".tmp.zip")
    if temp_zip.exists():
        temp_zip.unlink()

    print(f"[*] Compressing {image_path.name} into {output_zip.name} (this takes ~1-2 mins)...")
    try:
        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
            zf.write(image_path, arcname="full_emmc.bin")

        if output_zip.exists():
            output_zip.unlink()
        shutil.move(str(temp_zip), str(output_zip))

        # Calculate sha256
        print(f"[*] Calculating SHA-256 checksum for {output_zip.name}...")
        hasher = hashlib.sha256()
        with open(output_zip, "rb") as f:
            while c := f.read(65536):
                hasher.update(c)
        digest = hasher.hexdigest()

        sha_file = output_zip.with_suffix(".zip.sha256")
        sha_file.write_text(f"{digest}  {output_zip.name}\n")
        print(f"[+] SHA-256: {digest}")
        return True, digest
    except Exception as e:
        print(f"\n[-] Failed compressing raw image: {e}", file=sys.stderr)
        if temp_zip.exists():
            temp_zip.unlink()
        return False, None


def inject_partitions_into_raw_image(
    image_path: Path,
    calibration_dir: Path,
    partitions: Optional[List[str]] = None,
    dry_run: bool = False,
) -> Tuple[bool, List[str]]:
    """
    Inject personalized calibration partitions in-place into a raw eMMC image.
    Reads .bin or .img files from calibration_dir and writes them to exact GPT offsets.
    """
    if partitions is None:
        partitions = ALL_CALIBRATION_PARTITIONS

    if dry_run:
        print(f"[DRY-RUN] Simulating calibration injection into {image_path.name} from {calibration_dir.name}...")
        return True, partitions

    gpt = parse_gpt_from_raw_image(image_path)
    injected: List[str] = []

    # Validate every source before opening the target, so a bad sidecar cannot leave a half-injected image.
    sources: Dict[str, Path] = {}
    for part_name in partitions:
        if part_name not in gpt:
            continue
        source_file = calibration_dir / f"{part_name}.bin"
        if not source_file.exists():
            img_candidate = calibration_dir / f"{part_name}.img"
            if img_candidate.exists():
                source_file = img_candidate
        if not source_file.exists():
            continue
        slot_size = gpt[part_name]["byte_size"]
        if source_file.stat().st_size == 0:
            print(f"[-] Refusing to inject empty calibration file: {source_file}", file=sys.stderr)
            return False, []
        if source_file.stat().st_size > slot_size:
            print(
                f"[-] Refusing to inject oversized calibration file: {source_file.name} "
                f"(target slot is {slot_size} bytes).",
                file=sys.stderr,
            )
            return False, []
        if part_name != "fsc" and not _is_file_non_zero(source_file):
            print(f"[-] Refusing to inject blank calibration file: {source_file.name} (all zero bytes).", file=sys.stderr)
            return False, []
        sources[part_name] = source_file

    with open(image_path, "r+b") as f:
        for part_name in partitions:
            source_file = sources.get(part_name)
            if source_file is None:
                continue

            part_bytes = source_file.read_bytes()
            target_info = gpt[part_name]
            target_size = target_info["byte_size"]

            f.seek(target_info["byte_offset"])
            f.write(part_bytes)

            # Pad remainder with zeros if file is smaller than partition slot
            if len(part_bytes) < target_size:
                f.write(b"\x00" * (target_size - len(part_bytes)))

            injected.append(part_name)

        f.flush()

    return True, injected


def _is_file_non_zero(file_path: Path) -> bool:
    """Return True if the file contains at least one non-zero byte."""
    try:
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                if chunk != b"\x00" * len(chunk):
                    return True
    except OSError:
        return False
    return False


# ---------------------------------------------------------------------------
# Backup & Restore Workflows
# ---------------------------------------------------------------------------

def execute_raw_emmc_backup(
    backup_dir: Path,
    calibration_dir: Optional[Path] = None,
    loader: Optional[Path] = None,
    dry_run: bool = False,
) -> bool:
    """
    Execute full raw eMMC clone via EDL:
    edl rf <backup_dir>/full_emmc.bin --memory=eMMC [--loader=<loader>]
    Automatically extracts calibration partitions to:
      1. <backup_dir>/calibration/ (per-run archive)
      2. calibration_dir (active top-level folder)
    """
    backup_dir.mkdir(parents=True, exist_ok=True)
    image_path = backup_dir / "full_emmc.bin"

    if dry_run:
        print(f"[DRY-RUN] Simulating full raw eMMC backup into {image_path}...")
        # Create minimal synthetic raw image for dry-run verification
        create_synthetic_raw_image(image_path)
        archived_calib = backup_dir / "calibration"
        extract_partitions_from_raw_image(image_path, archived_calib)
        if calibration_dir:
            extract_partitions_from_raw_image(image_path, calibration_dir)
        return True

    print(f"[*] Dumping full raw eMMC to: {image_path.name} (this takes ~8-10 minutes)...")
    ok = run_edl_command(["rf", str(image_path)], loader=loader, dry_run=dry_run, timeout=2400)
    if not ok or not image_path.exists():
        _discard_incomplete_backup(backup_dir)
        print("[-] Full eMMC clone failed or was cancelled. Partial files were discarded.", file=sys.stderr)
        return False

    print("[*] Automatically extracting calibration sidecars from raw eMMC dump...")
    archived_calib = backup_dir / "calibration"
    sidecars_ok, reason = _extract_verified_sidecars(image_path, archived_calib)
    if not sidecars_ok:
        _discard_incomplete_backup(backup_dir)
        print(f"[-] Refusing incomplete backup: {reason}. Partial files were discarded.", file=sys.stderr)
        return False

    if calibration_dir:
        if not extract_partitions_from_raw_image(image_path, calibration_dir):
            print("[-] Could not stage calibration files in the active calibration folder.", file=sys.stderr)
            return False
        print(f"[+] Unique device calibration files extracted to: {calibration_dir}")

    return True


def verify_raw_backup(
    backup_dir: Path,
    critical_partitions: Optional[List[str]] = None,
) -> Tuple[bool, Dict]:
    """
    Verify raw eMMC backup and extracted calibration sidecars.
    """
    if critical_partitions is None:
        critical_partitions = DEFAULT_CALIBRATION_PARTITIONS

    image_path = backup_dir / "full_emmc.bin"
    if not image_path.exists():
        return False, {"error": "full_emmc.bin not found in backup directory"}

    try:
        gpt = parse_gpt_from_raw_image(image_path)
    except Exception as e:
        return False, {"error": f"Failed parsing GPT from backup: {e}"}

    meta = gpt.get("__metadata__", {})
    expected_bytes = meta.get("total_bytes", 0)
    actual_bytes = image_path.stat().st_size
    min_required_bytes = max(
        (info["byte_offset"] + info["byte_size"] for k, info in gpt.items() if k != "__metadata__"),
        default=0,
    )

    # Check calibration files in backup_dir/calibration or backup_dir
    calib_dir = backup_dir / "calibration"
    if not calib_dir.exists():
        calib_dir = backup_dir

    verified_partitions = []
    missing_critical = []
    empty_partitions = []

    for cp in critical_partitions:
        cp_file = calib_dir / f"{cp}.bin"
        if not cp_file.exists():
            cp_img = calib_dir / f"{cp}.img"
            if cp_img.exists():
                cp_file = cp_img

        if not cp_file.exists():
            missing_critical.append(cp)
            continue

        size = cp_file.stat().st_size
        if size == 0:
            empty_partitions.append(f"{cp_file.name} (0 bytes)")
            continue

        if cp != "fsc" and not _is_file_non_zero(cp_file):
            empty_partitions.append(f"{cp_file.name} (all zeros / sanitized)")
            continue

        verified_partitions.append({
            "label": cp,
            "filename": cp_file.name,
            "actual_bytes": size,
            "status": "ok",
        })

    is_complete = (
        len(missing_critical) == 0
        and len(empty_partitions) == 0
        and actual_bytes >= min_required_bytes > 0
    )

    report = {
        "directory": str(backup_dir),
        "image_file": image_path.name,
        "image_size_bytes": actual_bytes,
        "image_size_gb": round(actual_bytes / (1024 * 1024 * 1024), 2),
        "gpt_total_bytes": expected_bytes,
        "gpt_partitions_count": len([k for k in gpt if k != "__metadata__"]),
        "verified_partitions": verified_partitions,
        "missing_critical": missing_critical,
        "empty_partitions": empty_partitions,
        "is_complete": is_complete,
    }

    return is_complete, report


SECTOR_SIZE = 512
GPT_BACKUP_SECTORS = 33  # backup partition entries (32) + backup header (1)


def parse_storage_info_sectors(log_lines: List[str]) -> Optional[int]:
    """
    Parse total eMMC size (in 512-byte sectors) from Firehose getstorageinfo log lines.
    Supports both legacy key=value output (e.g. MSM8916 'num_partition_sectors=7675904')
    and newer JSON 'storage_info' reports ('total_blocks' + 'block_size').
    """
    kv: Dict[str, str] = {}
    for line in log_lines:
        text = line.strip()
        if '"storage_info"' in text:
            try:
                payload = text.replace("INFO:", "", 1).strip()
                si = json.loads(payload).get("storage_info", {})
                total_blocks = int(si.get("total_blocks", 0))
                block_size = int(si.get("block_size", 0))
                if total_blocks > 0 and block_size > 0:
                    return (total_blocks * block_size) // SECTOR_SIZE
            except (ValueError, TypeError, AttributeError):
                continue
        if "=" in text:
            key, val = text.split("=", 1)
            kv[key.strip()] = val.strip()

    if "num_partition_sectors" in kv:
        try:
            sectors = int(kv["num_partition_sectors"])
            sector_size = int(kv.get("SECTOR_SIZE_IN_BYTES", SECTOR_SIZE))
            if sectors > 0 and sector_size > 0:
                return (sectors * sector_size) // SECTOR_SIZE
        except ValueError:
            return None
    return None


def read_device_emmc_sectors(loader: Optional[Path] = None, timeout: int = 30) -> Optional[int]:
    """
    Query the stick's physical eMMC capacity via Firehose getstorageinfo XML.
    Returns the total number of 512-byte sectors, or None if unavailable.
    Expects the stick to already be in Firehose mode (e.g. after reading the GPT).
    """
    edl_cmd = find_edl_runner()
    if not edl_cmd:
        return None
    python_exe = edl_cmd[0]
    edl_dir = Path(__file__).resolve().parent.parent / "edl"
    if not edl_dir.exists():
        return None

    loader_arg = str(loader) if loader and loader.exists() else ""
    probe_code = (
        "import json, logging, sys\n"
        "from collections import defaultdict\n"
        "from edlclient.Config.usb_ids import default_ids\n"
        "from edlclient.Library.Connection.usblib import usb_class\n"
        "from edlclient.Library.firehose_client import firehose_client\n"
        "loader = sys.argv[1]\n"
        "cdc = usb_class(portconfig=default_ids, loglevel=logging.CRITICAL)\n"
        "if not cdc.connect():\n"
        "    sys.exit(2)\n"
        "try:\n"
        "    args = defaultdict(lambda: False)\n"
        "    args['--loader'] = loader\n"
        "    args['--memory'] = 'eMMC'\n"
        "    args['--sectorsize'] = '512'\n"
        "    args['--maxpayload'] = '0x100000'\n"
        "    args['--vid'] = None\n"
        "    args['--pid'] = None\n"
        "    args['--lun'] = None\n"
        "    args['--devicemodel'] = None\n"
        "    sahara = type('S', (), {'bit64': True, 'serial': 0, 'programmer': loader, 'hwid': 0, 'pkhash': ''})()\n"
        "    fc = firehose_client(args, cdc, sahara, logging.CRITICAL, lambda *a, **k: None)\n"
        "    fc.connect(None)\n"
        "    val = fc.firehose.xmlsend('<?xml version=\"1.0\" ?><data><getstorageinfo physical_partition_number=\"0\"/></data>')\n"
        "    logs = list(val.log) if val.log else []\n"
        "    print(json.dumps(logs))\n"
        "finally:\n"
        "    try:\n"
        "        cdc.close()\n"
        "    except Exception:\n"
        "        pass\n"
    )

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(edl_dir) + os.pathsep + env.get("PYTHONPATH", "")

    try:
        result = subprocess.run(
            [python_exe, "-X", "utf8", "-c", probe_code, loader_arg],
            env=env,
            cwd=str(edl_dir),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception:
        return None

    if result.returncode != 0:
        return None

    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            try:
                logs = json.loads(line)
                if isinstance(logs, list):
                    return parse_storage_info_sectors([str(x) for x in logs])
            except ValueError:
                continue
    return None


def read_device_total_sectors(loader: Optional[Path] = None) -> Optional[int]:
    """
    Return the stick's eMMC size in 512-byte sectors.
    First reads the primary GPT (which also uploads the Firehose loader if needed),
    then prefers the hardware size from Firehose getstorageinfo over the GPT backup
    LBA so a previously flashed smaller image cannot hide the real capacity.
    """
    gpt_sectors: Optional[int] = None
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "device_gpt.bin"
        if run_edl_command(["rs", "0", "34", str(out)], loader=loader) and out.exists():
            data = out.read_bytes()
            if len(data) >= 2 * SECTOR_SIZE and data[SECTOR_SIZE : SECTOR_SIZE + 8] == b"EFI PART":
                backup_lba = struct.unpack_from("<Q", data, SECTOR_SIZE + 32)[0]
                gpt_sectors = backup_lba + 1

    hw_sectors = read_device_emmc_sectors(loader=loader)
    if hw_sectors is not None:
        return hw_sectors
    return gpt_sectors


def check_image_fits(image_path: Path, device_sectors: int) -> Tuple[bool, str]:
    """
    Check that a raw image fits on an eMMC of device_sectors sectors: the file itself,
    and every GPT partition, which must end before the device's backup GPT.
    """
    gpt = parse_gpt_from_raw_image(image_path)
    parts = [p for name, p in gpt.items() if name != "__metadata__"]
    image_sectors = (image_path.stat().st_size + SECTOR_SIZE - 1) // SECTOR_SIZE
    last_usable = device_sectors - GPT_BACKUP_SECTORS - 1
    last_part_end = max((p["end_sector"] for p in parts), default=0)

    if image_sectors > device_sectors:
        return False, (
            f"image is {image_sectors} sectors but this stick's eMMC has only {device_sectors} "
            f"({(image_sectors - device_sectors) * SECTOR_SIZE / 1e6:.1f} MB too large)"
        )
    if last_part_end > last_usable:
        return False, (
            f"a partition ends at sector {last_part_end}, past this stick's last usable "
            f"sector {last_usable}"
        )
    return True, f"image fits ({image_sectors} of {device_sectors} sectors)"


def verify_flashed_image(image_path: Path, loader: Optional[Path] = None, sample_sectors: int = 64) -> bool:
    """
    Read back the GPT plus the first and last sectors of every partition and compare
    them with the image. edl can report success for writes the device rejected
    (bkerler/edl#809), so its exit status alone does not prove anything was written.
    """
    gpt = parse_gpt_from_raw_image(image_path)
    regions = [(0, 34)]
    for name, p in gpt.items():
        if name == "__metadata__":
            continue
        count = min(sample_sectors, p["num_sectors"])
        regions.append((p["start_sector"], count))
        if p["num_sectors"] > sample_sectors:
            regions.append((p["end_sector"] - sample_sectors + 1, sample_sectors))

    print(f"[*] Verifying flash by reading back {len(regions)} regions...")
    with open(image_path, "rb") as img, tempfile.TemporaryDirectory() as tmp:
        for start, count in regions:
            out = Path(tmp) / f"rb_{start}.bin"
            if not run_edl_command(["rs", str(start), str(count), str(out)], loader=loader) or not out.exists():
                print(f"[-] Read-back of sectors {start}+{count} failed.", file=sys.stderr)
                return False
            img.seek(start * SECTOR_SIZE)
            expected = img.read(count * SECTOR_SIZE)
            expected += b"\x00" * (count * SECTOR_SIZE - len(expected))
            if out.read_bytes() != expected:
                print(
                    f"[-] Sectors {start}+{count} on the stick do not match the image. "
                    "The flash did not complete.",
                    file=sys.stderr,
                )
                return False
    print("[+] Read-back matches the image.")
    return True


def flash_raw_emmc_via_edl(
    image_path: Path,
    calibration_dir: Optional[Path] = None,
    inject_calibration: bool = True,
    loader: Optional[Path] = None,
    dry_run: bool = False,
    device_sectors: Optional[int] = None,
) -> bool:
    """
    Flash a raw eMMC image via EDL mode:
    1. Checks the image fits this stick's eMMC (device_sectors, or read from its GPT).
    2. Injects calibration partitions in-place if requested.
    3. Runs 'edl wf <image_path> --memory=eMMC'.
    4. Verifies the write by reading back the GPT and partition edges.
    5. Runs 'edl reset' to reboot stick.
    """
    if not image_path.exists() and not dry_run:
        print(f"[-] Image file not found: {image_path}", file=sys.stderr)
        return False

    if not dry_run:
        if device_sectors is None:
            device_sectors = read_device_total_sectors(loader=loader)
        if device_sectors is None:
            print("[!] Could not determine this stick's eMMC size; skipping the size check.", file=sys.stderr)
        else:
            fits, reason = check_image_fits(image_path, device_sectors)
            if not fits:
                print(f"[-] Refusing to flash: {reason}.", file=sys.stderr)
                return False
            print(f"[+] Size check: {reason}.")

    if inject_calibration:
        if calibration_dir is None:
            print(
                "[-] Calibration injection was requested but no calibration directory was given. Refusing to flash.",
                file=sys.stderr,
            )
            return False
        print(f"[*] Injecting unique calibration files from {calibration_dir} into {image_path.name}...")
        ok, injected = inject_partitions_into_raw_image(
            image_path=image_path,
            calibration_dir=calibration_dir,
            dry_run=dry_run,
        )
        if not ok:
            print("[-] Calibration injection failed. Refusing to flash.", file=sys.stderr)
            return False
        if not injected:
            print("[-] No calibration partitions were injected; the image may be sanitized. Refusing to flash.", file=sys.stderr)
            return False
        print(f"[+] Successfully injected {len(injected)} partitions: {', '.join(injected)}")

        if not dry_run:
            try:
                target_gpt = parse_gpt_from_raw_image(image_path)
                missing_crit = [p for p in DEFAULT_CALIBRATION_PARTITIONS if p in target_gpt and p not in injected]
                if missing_crit:
                    print(
                        f"[-] Safety check failed: Critical calibration partitions missing from injection: {', '.join(missing_crit)}",
                        file=sys.stderr,
                    )
                    print("    Refusing to flash to prevent erasing modem IMEI or RF calibration.", file=sys.stderr)
                    return False
            except Exception as e:
                print(f"[!] Warning: Could not verify target image GPT: {e}", file=sys.stderr)

    print(f"\n[*] Flashing raw eMMC image to stick: {image_path.name}...")
    flash_ok = run_edl_command(["wf", str(image_path)], loader=loader, dry_run=dry_run, timeout=2400)
    if not flash_ok:
        print("[-] Raw image flashing failed.", file=sys.stderr)
        return False

    if not dry_run and not verify_flashed_image(image_path, loader=loader):
        print("[-] The stick is still in EDL mode; it was not rebooted.", file=sys.stderr)
        return False

    print("[*] Flashing complete. Rebooting device (edl reset)...")
    run_edl_command(["reset"], loader=loader, dry_run=dry_run)
    return True


def has_valid_calibration(
    calibration_dir: Path,
    critical_partitions: Optional[List[str]] = None,
) -> bool:
    """Check if calibration_dir contains non-empty, non-zeroed files for all critical partitions."""
    if critical_partitions is None:
        critical_partitions = DEFAULT_CALIBRATION_PARTITIONS

    if not calibration_dir.exists():
        return False

    for cp in critical_partitions:
        b_file = calibration_dir / f"{cp}.bin"
        i_file = calibration_dir / f"{cp}.img"
        candidate = b_file if (b_file.exists() and b_file.stat().st_size > 0) else (
            i_file if (i_file.exists() and i_file.stat().st_size > 0) else None
        )
        if candidate is None:
            return False
        if cp != "fsc" and not _is_file_non_zero(candidate):
            return False

    return True


def _is_raw_image_sanitized(image_path: Path, gpt: Dict[str, Dict]) -> bool:
    """Return True if modemst1 is present in GPT and contains only 0x00 bytes."""
    if "modemst1" not in gpt:
        return False
    info = gpt["modemst1"]
    try:
        with open(image_path, "rb") as f:
            f.seek(info["byte_offset"])
            remaining = info["byte_size"]
            while remaining > 0:
                chunk = f.read(min(remaining, 65536))
                if not chunk:
                    break
                if chunk != b"\x00" * len(chunk):
                    return False
                remaining -= len(chunk)
        return True
    except OSError:
        return True


def find_latest_valid_backup(
    project_root: Path,
    device_id: str,
    require_stock: bool = False,
) -> Optional[Path]:
    """
    Find the most recent valid backup directory containing an unsanitized full_emmc.bin.
    Excludes release dump folders ('_release_') and, when require_stock=True,
    prioritizes Stock Android backups (containing 'system' in GPT) over Linux dumps.
    """
    backups_dir = project_root / "backups"
    if not backups_dir.exists():
        return None

    prefix = f"{device_id.lower()}_"

    def _backup_sort_key(d: Path) -> Tuple[str, float, str]:
        # Extract embedded timestamp if present: e.g. YYYYMMDD_HHMMSS
        m = re.search(r"(\d{8}_\d{6})", d.name)
        ts_str = m.group(1) if m else ""
        try:
            mtime = d.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (ts_str, mtime, d.name)

    candidates = sorted(
        [
            d for d in backups_dir.iterdir()
            if d.is_dir()
            and d.name.lower().startswith(prefix)
            and "_release_" not in d.name.lower()
        ],
        key=_backup_sort_key,
        reverse=True,
    )

    valid_candidates: List[Tuple[bool, Path]] = []
    for c in candidates:
        img = c / "full_emmc.bin"
        if not img.exists() or img.stat().st_size == 0:
            continue

        try:
            gpt = parse_gpt_from_raw_image(img)
            size_ok, _ = _image_matches_gpt_size(img)
        except Exception:
            continue
        if not size_ok or _is_raw_image_sanitized(img, gpt):
            continue

        calib_subdir = c / "calibration"
        if calib_subdir.exists() and not has_valid_calibration(calib_subdir):
            continue

        valid_candidates.append(("system" in gpt, c))

    if not valid_candidates:
        return None

    if require_stock:
        for is_stock_layout, c in valid_candidates:
            if is_stock_layout:
                return c

    return valid_candidates[0][1]


# ---------------------------------------------------------------------------
# Synthetic GPT Generator for Unit Testing & Dry-Run
# ---------------------------------------------------------------------------

def create_synthetic_raw_image(
    image_path: Path,
    num_total_sectors: Optional[int] = None,
    partitions: Optional[List[Tuple[str, int, int]]] = None,
) -> None:
    """
    Generate a minimal synthetic raw eMMC image containing a valid Protective MBR,
    Primary GPT Header, and partition entries array for testing. The declared eMMC size
    defaults to the generated file's own size, so the GPT never lies about the dump.
    """
    import zlib

    if partitions is None:
        # Compact sector counts for fast unit tests and dry-runs (~2.7 MB file)
        partitions = [
            ("sbl1", 40, 64),
            ("fsc", 4096, 2),
            ("fsg", 4098, 64),
            ("modem", 4200, 128),
            ("modemst1", 4400, 64),
            ("modemst2", 4500, 64),
            ("persist", 4600, 128),
            ("sec", 4800, 32),
            ("boot", 4900, 128),
            ("rootfs", 5100, 256),
        ]

    sector_size = 512
    num_part_entries = 128
    part_entry_size = 128

    # Calculate required image size to contain partition array
    max_sector = max(s + count for _, s, count in partitions)
    header_sectors = 34  # MBR (0) + GPT Header (1) + 32 sectors for 128 entries
    file_sectors = max(max_sector, header_sectors + 64)
    if num_total_sectors is None:
        num_total_sectors = file_sectors

    image_path.parent.mkdir(parents=True, exist_ok=True)
    with open(image_path, "wb") as f:
        # Write empty file up to file_sectors
        f.seek(file_sectors * sector_size - 1)
        f.write(b"\x00")

        # 1. Protective MBR (Sector 0)
        f.seek(0)
        mbr = bytearray(512)
        mbr[510:512] = b"\x55\xAA"
        # Partition 1 entry in MBR (offset 446)
        mbr[446 + 4] = 0xEE  # GPT Protective partition type
        struct.pack_into("<I", mbr, 446 + 8, 1)  # Starting LBA 1
        struct.pack_into("<I", mbr, 446 + 12, min(0xFFFFFFFF, num_total_sectors - 1))
        f.write(mbr)

        # 2. Build Partition Entries Array (Sector 2, offset 1024)
        entries_buf = bytearray(num_part_entries * part_entry_size)
        type_guid = bytes.fromhex("ebd0a0a2b9e5443387c068b6b72699c7")  # Basic Data
        for i, (name, start, count) in enumerate(partitions):
            entry = bytearray(part_entry_size)
            entry[0:16] = type_guid
            entry[16:32] = bytes.fromhex(f"{i:032x}")
            end = start + count - 1
            struct.pack_into("<QQQ", entry, 32, start, end, 0)
            name_utf16 = name.encode("utf-16le")[:72]
            entry[56 : 56 + len(name_utf16)] = name_utf16
            entries_buf[i * part_entry_size : (i + 1) * part_entry_size] = entry

        entries_crc = zlib.crc32(entries_buf) & 0xFFFFFFFF

        # 3. Primary GPT Header (Sector 1, offset 512)
        f.seek(512)
        gpt_header = bytearray(512)
        struct.pack_into("<8s", gpt_header, 0, b"EFI PART")
        struct.pack_into("<4s", gpt_header, 8, b"\x00\x00\x01\x00")
        struct.pack_into("<I", gpt_header, 12, 92)  # Header size
        struct.pack_into("<Q", gpt_header, 24, 1)   # Current LBA
        struct.pack_into("<Q", gpt_header, 32, num_total_sectors - 1)  # Backup LBA
        struct.pack_into("<Q", gpt_header, 40, 34)  # First usable LBA
        struct.pack_into("<Q", gpt_header, 48, num_total_sectors - 34)  # Last usable LBA
        struct.pack_into("<Q", gpt_header, 72, 2)   # Partition entries LBA
        struct.pack_into("<I", gpt_header, 80, num_part_entries)
        struct.pack_into("<I", gpt_header, 84, part_entry_size)
        struct.pack_into("<I", gpt_header, 88, entries_crc)
        header_crc = zlib.crc32(gpt_header[:92]) & 0xFFFFFFFF
        struct.pack_into("<I", gpt_header, 16, header_crc)
        f.write(gpt_header)

        # Write Partition Entries Array
        f.seek(1024)
        f.write(entries_buf)

        # Write dummy data into partition sectors
        for name, start, count in partitions:
            f.seek(start * sector_size)
            # Write identifying tag inside the partition
            tag = f"PARTITION_{name.upper()}".encode("ascii")
            f.write((tag * ((count * sector_size // len(tag)) + 1))[: count * sector_size])
