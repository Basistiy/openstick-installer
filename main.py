#!/usr/bin/env python3
"""
OpenStick Installer
Cross-platform utility to backup stock partitions and install Linux on MSM8916 USB sticks.
"""

import argparse
import datetime
import json
import re
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Optional, Tuple

# Ensure package root is in python path
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from openstick import __version__
from openstick.bootstrap import ensure_environment
from openstick.devices import get_device_by_id, get_supported_devices, DeviceModel, CUSTOM_DEVICE
from openstick import ui
from openstick.ui import (
    print_banner,
    show_flashing_warning,
    show_board_menu,
    show_device_info,
    prompt_backup_partitions,
    prompt_custom_image_path,
    show_adb_guidance,
    show_backup_summary,
    show_action_menu,
    show_post_install_info,
    show_shared_identity_warning,
    format_size,
)
from openstick import adb
from openstick import edl
from openstick import fastboot
from openstick import network
from openstick import releases

_LAST_DETECTED_IMEI: Optional[str] = None


def get_last_detected_imei() -> Optional[str]:
    """Return the modem IMEI detected during the most recent connection check."""
    return _LAST_DETECTED_IMEI


def set_last_detected_imei(imei: Optional[str]) -> None:
    """Explicitly set or clear the cached modem IMEI."""
    global _LAST_DETECTED_IMEI
    _LAST_DETECTED_IMEI = imei


def confirm(question: str) -> bool:
    """Ask before using what could be the wrong device or backup. No answer, or nobody to ask, means no."""
    try:
        return input(f"{question} [y/N]: ").strip().lower().startswith("y")
    except EOFError:
        print()
        return False


def ensure_device_in_edl(device: DeviceModel, dry_run: bool = False) -> bool:
    """
    Ensure the device is connected in Qualcomm 9008 EDL mode.
    Attempts all non-invasive software reboot mechanisms before proposing
    the user use the physical hardware recovery button or short EDL pins:
      1. Qualcomm 9008 EDL mode check (already in EDL)
      2. Fastboot mode check ('fastboot oem reboot-edl')
      3. ADB mode check ('adb reboot edl' or 'adb reboot bootloader' -> 'fastboot oem reboot-edl')
      4. OpenStick Linux SSH check (reboot to bootloader via SSH -> Fastboot -> EDL)
    """
    if dry_run:
        print("[+] Device is already in Qualcomm 9008 EDL mode.")
        return True

    edl.warn_if_missing_linux_udev_rules()

    if edl.is_edl_connected():
        print("[+] Device is already in Qualcomm 9008 EDL mode.")
        return edl.check_edl_usb_permissions()

    def attempt_software_reboot() -> bool:
        """Scan all software interfaces and attempt to transition device to EDL mode."""
        global _LAST_DETECTED_IMEI

        # 1. Direct EDL check
        if edl.is_edl_connected():
            print("[+] Qualcomm 9008 EDL device detected!")
            return True

        # 2. Fastboot mode check
        fb_devices = fastboot.get_fastboot_devices()
        if len(fb_devices) > 1:
            print("[-] More than one device is in Fastboot mode. Unplug the others, then scan again.")
            return False
        if fb_devices:
            fb_dev = fb_devices[0]
            print(f"[+] Found Fastboot device: {fb_dev.serial}")
            if not confirm("Is this the stick, and not a phone?"):
                print("[-] Unplug the other device, then scan again.")
                return False
            print("[*] Transitioning device to Qualcomm EDL mode (9008) via 'fastboot oem reboot-edl'...")
            if fastboot.reboot_to_edl(fb_dev.serial, dry_run=dry_run):
                if edl.wait_for_edl(timeout=30, dry_run=dry_run):
                    return True
                print("[-] Fastboot reboot command sent, but EDL device was not detected within timeout.")
            else:
                print("[-] Failed to issue reboot command via Fastboot.")
        elif fastboot.is_fastboot_usb_connected():
            print("\n" + "=" * 70, file=sys.stderr)
            print("[!] FASTBOOT USB DEVICE DETECTED (05C6:9091 or 18D1:D00D), BUT DRIVER NOT BOUND", file=sys.stderr)
            print("=" * 70, file=sys.stderr)
            print("The device is in bootloader/fastboot mode, but 'fastboot devices'", file=sys.stderr)
            print("cannot see it because the host OS (e.g. Windows) has no driver bound to this interface.", file=sys.stderr)
            print("\nRecommended remedies:", file=sys.stderr)
            print("  1. Hardware Reset Button: Unplug the stick, hold down the physical reset button", file=sys.stderr)
            print("     while plugging it into USB to land in Qualcomm 9008 EDL mode directly.", file=sys.stderr)
            print("  2. Or use Zadig (https://zadig.akeo.ie) to install 'WinUSB' on that device.", file=sys.stderr)
            print("=" * 70 + "\n", file=sys.stderr)

        # 3. ADB mode check
        adb_devices = adb.get_stick_candidates()
        if len(adb_devices) > 1:
            print("[-] More than one Android device could be the stick. Unplug the others, then scan again.")
            return False
        if adb_devices:
            adb_dev = adb_devices[0]
            print(f"[+] Found ADB device: {adb_dev.serial} (Model: {adb_dev.model or 'unknown'})")
            # Some older phones have the same chipset
            if not confirm("Is this the stick, and not a phone?"):
                print("[-] Unplug the other device, then scan again.")
                return False

            # Query modem IMEI before prepare_root() as well: on ro.secure=1 boards (e.g. HMUF),
            # unprivileged shell can already read 'dumpsys iphonesubinfo', whereas restarting adbd
            # briefly drops the USB FunctionFS / TCP ADB transport.
            _LAST_DETECTED_IMEI = adb.get_device_imei(adb_dev.serial, dry_run=dry_run)

            print("[*] Preparing root privileges on device...")
            adb.prepare_root(adb_dev.serial)

            # Retry IMEI query after root elevation if unprivileged query returned None
            if not _LAST_DETECTED_IMEI:
                _LAST_DETECTED_IMEI = adb.get_device_imei(adb_dev.serial, dry_run=dry_run)
            if _LAST_DETECTED_IMEI:
                print(f"[+] Detected modem IMEI: {_LAST_DETECTED_IMEI}")

            print("[*] Attempting reboot to Qualcomm EDL mode (9008) via 'adb reboot edl'...")
            adb.reboot_to_edl(adb_dev.serial, dry_run=dry_run)
            if edl.wait_for_edl(timeout=10, dry_run=dry_run):
                return True

            # If not in EDL, check if device rebooted into Fastboot mode
            fb_dev = fastboot.wait_for_device(timeout=8)
            if fb_dev:
                print(f"[+] Device entered Fastboot mode ({fb_dev.serial}).")
                print("[*] Transitioning to Qualcomm EDL mode via 'fastboot oem reboot-edl'...")
                if fastboot.reboot_to_edl(fb_dev.serial, dry_run=dry_run):
                    if edl.wait_for_edl(timeout=30, dry_run=dry_run):
                        return True
            elif fastboot.is_fastboot_usb_connected():
                print("\n[!] Device entered Fastboot mode, but host has no fastboot driver bound.")
                print("    Unplug the stick, hold the physical reset button while plugging into USB to enter 9008 directly.")

            # If still not in EDL or Fastboot, try explicit adb reboot bootloader
            print("[*] Trying 'adb reboot bootloader'...")
            adb.reboot_to_bootloader(adb_dev.serial, dry_run=dry_run)
            fb_dev = fastboot.wait_for_device(timeout=15)
            if fb_dev:
                print(f"[+] Device entered Fastboot mode ({fb_dev.serial}).")
                print("[*] Transitioning to Qualcomm EDL mode via 'fastboot oem reboot-edl'...")
                if fastboot.reboot_to_edl(fb_dev.serial, dry_run=dry_run):
                    if edl.wait_for_edl(timeout=30, dry_run=dry_run):
                        return True
            elif fastboot.is_fastboot_usb_connected():
                print("\n[!] Device entered Fastboot mode, but host has no fastboot driver bound.")
                print("    Unplug the stick, hold the physical reset button while plugging into USB to enter 9008 directly.")

        # 4. OpenStick Linux (SSH) check
        stick = network.find_stick_device(dry_run=dry_run)
        if stick:
            ip, banner = stick
            print(f"[+] Found OpenStick running Linux at {ip} ({banner})")
            if not _LAST_DETECTED_IMEI:
                _LAST_DETECTED_IMEI = network.get_stick_imei(ip, wait_seconds=4, dry_run=dry_run)
                if _LAST_DETECTED_IMEI:
                    print(f"[+] Detected modem IMEI: {_LAST_DETECTED_IMEI}")
            print("[*] Attempting soft-reboot to Fastboot/EDL via SSH ('sudo systemctl reboot --reboot-argument=bootloader')...")
            if network.reboot_stick_to_bootloader(ip, dry_run=dry_run):
                print("[*] Reboot command issued. Waiting for Fastboot mode...")
                start_wait = time.time()
                while time.time() - start_wait < 20:
                    if edl.is_edl_connected():
                        print("[+] Qualcomm 9008 EDL device detected directly!")
                        return True
                    fb_dev = fastboot.wait_for_device(timeout=2)
                    if fb_dev:
                        print(f"[+] Device entered Fastboot mode ({fb_dev.serial})!")
                        print("[*] Transitioning to Qualcomm EDL mode via 'fastboot oem reboot-edl'...")
                        if fastboot.reboot_to_edl(fb_dev.serial, dry_run=dry_run):
                            if edl.wait_for_edl(timeout=30, dry_run=dry_run):
                                return True
                        break
                    time.sleep(1)
            else:
                print("[-] Could not automatically authenticate via SSH with default credentials.")
                print(f"    You can run in another terminal: ssh user@{ip} and type: sudo systemctl reboot --reboot-argument=bootloader")

        return False

    # Attempt automatic software discovery and reboot before prompting hardware methods
    if attempt_software_reboot():
        return True

    # Software reboot was not successful or no supported device found: prompt the user
    while not edl.is_edl_connected():
        show_adb_guidance(device)
        try:
            retry = input("Press [Enter] to scan again, or 'q' to cancel: ").strip().lower()
            if retry in ("q", "quit", "cancel"):
                return False
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return False

        if attempt_software_reboot():
            return True

    return edl.is_edl_connected()


def handle_partition_backup(
    device: DeviceModel,
    dry_run: bool = False,
    detected_imei: Optional[str] = None,
) -> Tuple[bool, Optional[Path]]:
    """Handle ADB reboot to EDL and complete raw eMMC + calibration backup flow."""
    print("\n[*] Initializing partition backup sequence...")

    if not ensure_device_in_edl(device, dry_run=dry_run):
        print("[-] Could not enter Qualcomm 9008 EDL mode for backup.", file=sys.stderr)
        return False, None

    if detected_imei is None:
        detected_imei = get_last_detected_imei()
    if detected_imei is None and dry_run:
        detected_imei = "860123456789014"

    # Prepare timestamped backup directory (including IMEI if detected)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backups_root = (PROJECT_ROOT / ".cache" / "dry_run_backups") if dry_run else (PROJECT_ROOT / "backups")
    dir_name = f"{device.id}_{timestamp}_{detected_imei}" if detected_imei else f"{device.id}_{timestamp}"
    backup_dir = backups_root / dir_name
    calibration_dir = (PROJECT_ROOT / ".cache" / "dry_run_calibration") if dry_run else (PROJECT_ROOT / "calibration")
    loader = edl.resolve_loader(device.recommended_loader)
    if not loader and not dry_run:
        print("\n[-] Error: Qualcomm Firehose programmer (loader) not found!", file=sys.stderr)
        print("    MSM8916 EDL operations require 'prog_emmc_firehose_8916.mbn' in the 'loaders/' folder.", file=sys.stderr)
        print("    Please ensure 'loaders/prog_emmc_firehose_8916.mbn' exists and retry.\n", file=sys.stderr)
        return False, None

    print(f"[*] Target backup destination: {backup_dir.relative_to(PROJECT_ROOT) if not dry_run else backup_dir}")
    if detected_imei:
        print(f"[*] Modem IMEI associated with backup: {detected_imei}")
    if loader:
        print(f"[*] Using Firehose programmer: {loader.name}")

    # Execute full raw eMMC clone and automatic calibration extraction
    success = edl.execute_raw_emmc_backup(
        backup_dir=backup_dir,
        calibration_dir=calibration_dir,
        loader=loader,
        dry_run=dry_run,
    )

    if success:
        # Write metadata sidecar
        info = {
            "device_id": device.id,
            "device_name": device.name,
            "timestamp": timestamp,
            "imei": detected_imei,
            "created_at": datetime.datetime.now().isoformat(),
        }
        try:
            (backup_dir / "backup_info.json").write_text(json.dumps(info, indent=2))
        except OSError:
            pass

        is_complete, report = edl.verify_raw_backup(
            backup_dir=backup_dir,
            critical_partitions=device.critical_partitions,
        )
        if detected_imei:
            report["imei"] = detected_imei
        show_backup_summary(report, calibration_dir=calibration_dir)
        return is_complete, backup_dir
    else:
        print("[-] Backup failed or was interrupted.", file=sys.stderr)
        return False, None


def _backup_matches_calibration(backup_dir: Path, calibration_dir: Path) -> bool:
    """
    Verify that a backup directory belongs to the exact stick whose active calibration
    is staged in calibration_dir by comparing modemst1.bin byte-for-byte.
    """
    active_modemst1 = calibration_dir / "modemst1.bin"
    if not active_modemst1.is_file() or active_modemst1.stat().st_size == 0:
        return False

    backup_modemst1 = backup_dir / "calibration" / "modemst1.bin"
    if not backup_modemst1.is_file():
        backup_modemst1 = backup_dir / "modemst1.bin"
    if not backup_modemst1.is_file() or backup_modemst1.stat().st_size == 0:
        return False

    try:
        return backup_modemst1.read_bytes() == active_modemst1.read_bytes()
    except OSError:
        return False


def backfill_backup_imei(backup_dir: Path, imei: str) -> Optional[Path]:
    """
    Retroactively attach a newly discovered modem IMEI to an existing backup directory
    created without one (e.g. when EDL mode was entered via hardware reset pin / Fastboot).
    Updates backup_info.json and appends _<imei> to the folder name if missing.
    """
    if not backup_dir or not backup_dir.is_dir() or not adb.validate_imei(imei):
        return None

    clean_imei = imei.strip()
    info_path = backup_dir / "backup_info.json"
    info: dict = {}
    if info_path.is_file():
        try:
            loaded = json.loads(info_path.read_text())
            if isinstance(loaded, dict):
                info = loaded
        except (OSError, ValueError):
            info = {}

    existing_imei = info.get("imei")
    if isinstance(existing_imei, str) and adb.validate_imei(existing_imei):
        return backup_dir

    m_suffix = re.search(r"_([0-9]{14,15})$", backup_dir.name)
    if m_suffix and adb.validate_imei(m_suffix.group(1)) and m_suffix.group(1) != clean_imei:
        return backup_dir

    info["imei"] = clean_imei
    try:
        info_path.write_text(json.dumps(info, indent=2))
    except OSError:
        pass

    target_dir = backup_dir
    if not m_suffix:
        candidate_dir = backup_dir.parent / f"{backup_dir.name}_{clean_imei}"
        if not candidate_dir.exists():
            try:
                backup_dir.rename(candidate_dir)
                target_dir = candidate_dir
            except OSError:
                target_dir = backup_dir

    return target_dir


def handle_linux_install(
    device: DeviceModel,
    dry_run: bool = False,
    backup_dir: Optional[Path] = None,
    custom_image_path: Optional[str] = None,
) -> bool:
    """Download general-purpose Linux image (or prepare custom image), inject calibration, and flash via EDL."""
    print("\n" + "=" * 65)
    title_target = "CUSTOM LINUX IMAGE" if device.id == "custom" else f"FOR {device.name.split()[0].upper()}"
    print(f"       INSTALLING OPENSTICK LINUX (DEBIAN) {title_target}")
    print("=" * 65)
    show_flashing_warning(mode="linux")

    calibration_dir = (PROJECT_ROOT / ".cache" / "dry_run_calibration") if dry_run else (PROJECT_ROOT / "calibration")
    loader = edl.resolve_loader(device.recommended_loader)
    if not loader and not dry_run:
        print("\n[-] Error: Qualcomm Firehose programmer (loader) not found!", file=sys.stderr)
        print("    MSM8916 EDL operations require 'prog_emmc_firehose_8916.mbn' in the 'loaders/' folder.", file=sys.stderr)
        print("    Please ensure 'loaders/prog_emmc_firehose_8916.mbn' exists and retry.\n", file=sys.stderr)
        return False

    # 1. Safety check: ensure calibration files exist
    if not edl.has_valid_calibration(calibration_dir, device.critical_partitions) and not dry_run:
        print(f"[!] Critical calibration files not detected in: {calibration_dir}")
        # Try checking previous backups
        latest_backup = edl.find_latest_valid_backup(PROJECT_ROOT, device.id)
        if latest_backup:
            print(f"[*] Found previous backup in {latest_backup.name}.")
            if not confirm("Is it from this stick?"):
                print("[-] Nothing was changed. Run again and take a backup of this stick.")
                return False
            print("[*] Extracting calibration files...")
            edl.extract_partitions_from_raw_image(latest_backup / "full_emmc.bin", calibration_dir)

        if not edl.has_valid_calibration(calibration_dir, device.critical_partitions):
            print("[-] Unable to locate critical calibration files (modemst1, modemst2, fsg, fsc, persist, sec).", file=sys.stderr)
            print("    Please run the backup step or place your partition files into calibration/ first.", file=sys.stderr)
            return False

    # 2. Image resolution: custom image vs. GitHub Release / local dist
    raw_image: Optional[Path] = None
    if device.id == "custom" or custom_image_path:
        if not custom_image_path:
            chosen_path = ui.prompt_custom_image_path(dry_run=dry_run)
        else:
            chosen_path = Path(custom_image_path).expanduser().resolve()

        ok, raw_image = releases.prepare_custom_raw_image(
            image_path=chosen_path,
            project_root=PROJECT_ROOT,
            dry_run=dry_run,
        )
        if not ok or not raw_image:
            print("[-] Failed to prepare custom raw image for flashing.", file=sys.stderr)
            return False
    else:
        # Fetch latest release from GitHub (with fallback to local dist/ package if present)
        local_dist_zip = PROJECT_ROOT / "dist" / f"openstick-{device.id}-linux.zip"
        extracted_dir: Optional[Path] = None

        if not dry_run:
            print(f"[*] Fetching latest firmware releases from GitHub ({releases.DEFAULT_GITHUB_REPO})...")
            release = releases.get_latest_release()
            release_tag = release.get("tag_name", "latest") if release else None
            if release_tag:
                print(f"[+] Found release: '{release_tag}'")
            asset = releases.find_matching_asset(release, device.id, mode="linux") if release else None

            if asset and release_tag:
                ok, extracted_dir = releases.download_and_extract_asset(
                    asset=asset,
                    tag_name=release_tag,
                    project_root=PROJECT_ROOT,
                    mode="linux",
                    dry_run=False,
                )
                if not ok or not extracted_dir:
                    print("[-] Failed downloading or extracting Linux release.", file=sys.stderr)
                    return False
            elif local_dist_zip.is_file():
                print(f"[+] Using local release package: dist/{local_dist_zip.name}")
                ok, extracted_dir = releases.extract_local_release_zip(local_dist_zip, PROJECT_ROOT)
                if not ok or not extracted_dir:
                    print("[-] Failed extracting local Linux release package.", file=sys.stderr)
                    return False
            else:
                if not release:
                    print("[-] Could not reach GitHub Releases API or no published releases found.", file=sys.stderr)
                else:
                    print(f"[-] No matching Linux image found in release '{release_tag}' for board '{device.id}'.", file=sys.stderr)
                    if device.id == "ufi003":
                        print("    Build one with: python3 scripts/build_ufi003_image.py", file=sys.stderr)
                    print(
                        f"    Expected asset name like: openstick-{device.id}-linux.zip or openstick-{device.id}-debian.zip",
                        file=sys.stderr,
                    )
                return False
        else:
            print(f"[DRY-RUN] Simulating GitHub Releases fetch ({releases.DEFAULT_GITHUB_REPO})...")
            release_tag = "v0.1.0"
            print(f"[+] Found release: '{release_tag}'")
            asset = {"name": f"openstick-{device.id}-linux.zip", "browser_download_url": "mock://", "size": 150000000}
            ok, extracted_dir = releases.download_and_extract_asset(
                asset=asset,
                tag_name=release_tag,
                project_root=PROJECT_ROOT,
                mode="linux",
                dry_run=True,
            )
            if not ok or not extracted_dir:
                print("[-] Failed downloading or extracting Linux release.", file=sys.stderr)
                return False

        # Locate raw eMMC image in extracted folder
        raw_image = releases.find_raw_image_in_dir(extracted_dir)
        if not raw_image and not dry_run:
            print(f"[-] No raw eMMC image (full_emmc.bin) found inside {extracted_dir.name}.", file=sys.stderr)
            return False

        if not raw_image and dry_run:
            raw_image = extracted_dir / "full_emmc.bin"
            if not raw_image.exists():
                edl.create_synthetic_raw_image(raw_image)

    # 3. Ensure device is in EDL mode
    if not ensure_device_in_edl(device, dry_run=dry_run):
        print("[-] Device must be in Qualcomm 9008 EDL mode to flash.", file=sys.stderr)
        return False

    # 7. Inject calibration in-place and flash raw image via EDL.
    # A full dump taken from this stick in this session gives its exact eMMC size;
    # otherwise flash_raw_emmc_via_edl reads it from the stick's GPT.
    device_sectors: Optional[int] = None
    if backup_dir and (backup_dir / "full_emmc.bin").exists():
        device_sectors = (backup_dir / "full_emmc.bin").stat().st_size // 512

    if device.expand_rootfs and not dry_run:
        if device_sectors is None:
            device_sectors = edl.read_device_total_sectors(loader=loader)
        if device_sectors is None:
            print("[-] Could not read this stick's eMMC size. Refusing to flash.", file=sys.stderr)
            return False
        ok, reason = edl.expand_rootfs_to_device(raw_image, device_sectors)
        if not ok:
            print(f"[-] Could not fit the image to this stick: {reason}.", file=sys.stderr)
            return False
        print(f"[+] Image fitted to this stick: {reason}.")

    flash_ok = edl.flash_raw_emmc_via_edl(
        image_path=raw_image,
        calibration_dir=calibration_dir,
        inject_calibration=True,
        loader=loader,
        dry_run=dry_run,
        device_sectors=device_sectors,
    )

    if flash_ok:
        detected_ip = network.wait_for_debian_boot(timeout=60, dry_run=dry_run)
        if detected_ip:
            network.ensure_stick_led_test(detected_ip, dry_run=dry_run)
        detected_imei = get_last_detected_imei()
        if detected_ip and not detected_imei:
            print("[*] Querying modem IMEI from Debian Linux over SSH...")
            detected_imei = network.get_stick_imei(detected_ip, wait_seconds=16, dry_run=dry_run)
            if detected_imei:
                set_last_detected_imei(detected_imei)
                print(f"[+] Detected modem IMEI: {detected_imei}")

        if detected_imei:
            target_backup = backup_dir
            if target_backup is None and not dry_run:
                candidate = edl.find_latest_valid_backup(PROJECT_ROOT, device.id)
                if candidate and _backup_matches_calibration(candidate, calibration_dir):
                    target_backup = candidate
            if target_backup and target_backup.is_dir():
                prev_name = target_backup.name
                updated_dir = backfill_backup_imei(target_backup, detected_imei)
                if updated_dir and updated_dir.name != prev_name:
                    try:
                        rel_path = updated_dir.relative_to(PROJECT_ROOT)
                    except ValueError:
                        rel_path = updated_dir
                    print(f"[+] Updated backup metadata and folder with IMEI: {rel_path}")

        show_post_install_info(
            "linux",
            detected_ip=detected_ip,
            detected_imei=detected_imei,
            device_id=device.id,
        )
        if device.id == "ufi003":
            show_shared_identity_warning()
        return True
    return False


def handle_stock_recovery(
    device: DeviceModel,
    dry_run: bool = False,
) -> bool:
    """Restore stock factory firmware from backups/ via EDL."""
    print("\n" + "=" * 65)
    print(f"       RESTORING STOCK FACTORY BACKUP FOR {device.name.split()[0].upper()}")
    print("=" * 65)
    show_flashing_warning(mode="stock")

    loader = edl.resolve_loader(device.recommended_loader)
    if not loader and not dry_run:
        print("\n[-] Error: Qualcomm Firehose programmer (loader) not found!", file=sys.stderr)
        print("    MSM8916 EDL operations require 'prog_emmc_firehose_8916.mbn' in the 'loaders/' folder.", file=sys.stderr)
        print("    Please ensure 'loaders/prog_emmc_firehose_8916.mbn' exists and retry.\n", file=sys.stderr)
        return False

    # 1. Locate latest backup with full_emmc.bin
    backup_dir = edl.find_latest_valid_backup(PROJECT_ROOT, device.id, require_stock=True)
    if not backup_dir and not dry_run:
        print("[-] No valid full_emmc.bin backup found in backups/.", file=sys.stderr)
        return False

    if dry_run and not backup_dir:
        backup_dir = PROJECT_ROOT / ".cache" / "dry_run_backups" / f"{device.id}_mock"
        backup_dir.mkdir(parents=True, exist_ok=True)
        edl.create_synthetic_raw_image(backup_dir / "full_emmc.bin")

    image_path = backup_dir / "full_emmc.bin"
    print(f"[*] Found backup: {image_path.relative_to(PROJECT_ROOT) if not dry_run else image_path.name}")
    # Another stick's backup would give this one that stick's IMEI and radio data
    if not dry_run and not confirm("Is it from this stick?"):
        print("[-] Nothing was changed.")
        return False

    # 2. Ensure device is in EDL mode
    if not ensure_device_in_edl(device, dry_run=dry_run):
        print("[-] Device must be in Qualcomm 9008 EDL mode to restore backup.", file=sys.stderr)
        return False

    # 3. Flash full backup image directly (no injection needed as it already has original calibration)
    flash_ok = edl.flash_raw_emmc_via_edl(
        image_path=image_path,
        inject_calibration=False,
        loader=loader,
        dry_run=dry_run,
    )

    if flash_ok:
        show_post_install_info("stock")
        return True
    return False


def handle_create_release_image(
    device: DeviceModel,
    dry_run: bool = False,
) -> bool:
    """Dump full raw eMMC from device in EDL, sanitize sensitive data, and package release zip."""
    print("\n" + "=" * 65)
    print(f"       CREATING SANITIZED RELEASE IMAGE FOR {device.name.split()[0].upper()}")
    print("=" * 65)

    if not ensure_device_in_edl(device, dry_run=dry_run):
        print("[-] Device must be in Qualcomm 9008 EDL mode to dump eMMC.", file=sys.stderr)
        return False

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = (PROJECT_ROOT / ".cache" / "dry_run_backups" / f"{device.id}_release_{timestamp}") if dry_run else (PROJECT_ROOT / "backups" / f"{device.id}_release_{timestamp}")
    calibration_dir = (PROJECT_ROOT / ".cache" / "dry_run_calibration") if dry_run else (PROJECT_ROOT / "calibration")
    loader = edl.resolve_loader(device.recommended_loader)
    if not loader and not dry_run:
        print("\n[-] Error: Qualcomm Firehose programmer (loader) not found!", file=sys.stderr)
        print("    MSM8916 EDL operations require 'prog_emmc_firehose_8916.mbn' in the 'loaders/' folder.", file=sys.stderr)
        print("    Please ensure 'loaders/prog_emmc_firehose_8916.mbn' exists and retry.\n", file=sys.stderr)
        return False

    print(f"[*] Target backup destination: {backup_dir.name}")
    success = edl.execute_raw_emmc_backup(
        backup_dir=backup_dir,
        calibration_dir=calibration_dir,
        loader=loader,
        dry_run=dry_run,
    )

    if not success:
        print("[-] eMMC dump failed or was cancelled.", file=sys.stderr)
        return False

    raw_image = backup_dir / "full_emmc.bin"
    if not raw_image.exists():
        print(f"[-] Dump file not found: {raw_image}", file=sys.stderr)
        return False

    # Reboot device back so it is not stuck in EDL mode
    print("[*] eMMC dump complete. Rebooting device (edl reset)...")
    edl.run_edl_command(["reset"], loader=loader, dry_run=dry_run)

    print("\n[*] Sanitizing raw eMMC dump offline...")
    print("    - Zeroing unique IMEI, radio calibration, and private data partitions...")
    print("    - Cleaning rootfs command history, user & host SSH keys, and system logs...")
    print("    - Installing first-boot SSH host key regeneration service...")
    print("    - Ensuring /usr/local/bin/led-test is installed in rootfs...")
    ok, summary = edl.sanitize_raw_image(raw_image, clean_rootfs=True, dry_run=dry_run)
    if not ok:
        print("[-] Sanitization failed.", file=sys.stderr)
        return False

    print("\n[+] Offline sanitization completed successfully!")
    print("-" * 65)
    print(f"{'Partition':<16} {'Start Sector':<14} {'Sectors':<12} {'Size':<10}")
    print("-" * 65)
    for s in summary:
        print(f"{s['partition']:<16} {s['start_sector']:<14} {s['num_sectors']:<12} {format_size(s['byte_size']):<10}")
    print("-" * 65)

    # Package into dist/
    dist_dir = (PROJECT_ROOT / ".cache" / "dry_run_dist") if dry_run else (PROJECT_ROOT / "dist")
    zip_path = dist_dir / f"openstick-{device.id}-linux.zip"
    print(f"\n[*] Packaging sanitized firmware into {zip_path.name}...")
    compress_ok, digest = edl.compress_raw_image_to_zip(
        image_path=raw_image,
        output_zip=zip_path,
        dry_run=dry_run,
    )

    if not compress_ok:
        print("[-] Packaging release zip failed.", file=sys.stderr)
        return False

    # Also update local cache if cached releases exist
    releases_cache_root = PROJECT_ROOT / ".cache" / "releases"
    if releases_cache_root.exists() and not dry_run:
        for cached_tag_dir in releases_cache_root.iterdir():
            if not cached_tag_dir.is_dir():
                continue
            local_cached_img = cached_tag_dir / f"openstick-{device.id}-linux" / "full_emmc.bin"
            if local_cached_img.parent.exists():
                try:
                    print(f"[*] Updating local release cache at {cached_tag_dir.name}/{local_cached_img.parent.name}...")
                    shutil.copy2(str(raw_image), str(local_cached_img))
                except Exception:
                    pass

    print("\n" + "=" * 65)
    print("       RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY")
    print("=" * 65)
    print(f"  - Image Archive:  {zip_path.relative_to(PROJECT_ROOT) if not dry_run else zip_path.name} ({format_size(zip_path.stat().st_size) if zip_path.exists() else 'N/A'})")
    print(f"  - SHA-256 Digest: {digest}")
    print(f"  - Calibration:    Saved safely in {calibration_dir.relative_to(PROJECT_ROOT) if not dry_run else calibration_dir.name}/")
    print("  - Includes:       /usr/local/bin/led-test pre-installed")
    print("=" * 65 + "\n")
    return True


def handle_sanitize_image(image_path_str: str) -> bool:
    """Sanitize a raw eMMC image dump for public release."""
    image_path = Path(image_path_str).resolve()
    if not image_path.exists():
        print(f"[-] Image file not found: {image_path}", file=sys.stderr)
        return False

    print("\n" + "=" * 65)
    print("           RAW eMMC IMAGE SANITIZATION UTILITY")
    print("=" * 65)
    print(f"Target image: {image_path}")
    print("[*] Zeroing out IMEI, radio calibration, and private data partitions...")

    ok, summary = edl.sanitize_raw_image(image_path)
    if ok:
        print("\n[+] Sanitization completed successfully!")
        print("-" * 65)
        print(f"{'Partition':<16} {'Start Sector':<14} {'Sectors':<12} {'Size':<10}")
        print("-" * 65)
        for s in summary:
            print(f"{s['partition']:<16} {s['start_sector']:<14} {s['num_sectors']:<12} {format_size(s['byte_size']):<10}")
        print("-" * 65)
        print(f"[+] {image_path.name} is now clean and ready to compress for GitHub Releases.\n")
        return True
    return False


def main():
    supported_ids = list(get_supported_devices().keys())
    supported_quoted = ", ".join(f"'{k}'" for k in supported_ids)

    parser = argparse.ArgumentParser(description="OpenStick MSM8916 Linux Installer")
    parser.add_argument(
        "--version",
        "-v",
        action="version",
        version=f"OpenStick Installer v{__version__}",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulate execution without modifying hardware")
    parser.add_argument("--skip-bootstrap", action="store_true", help="Skip virtual environment bootstrap check")
    parser.add_argument("--board", "--model", type=str, help=f"Specify board directly (e.g. {', '.join(supported_ids)}, custom)")
    parser.add_argument("--custom-image", type=str, help="Path to custom raw eMMC image (.bin, .img) or zip package to flash")
    parser.add_argument("--sanitize-image", type=str, help="Zero out unique partitions from a full_emmc.bin image")
    parser.add_argument("--create-release", action="store_true", help="Dump raw eMMC, sanitize, and package new release zip")
    parser.add_argument("--find", action="store_true", help="Scan network to find connected OpenStick running Linux")
    args = parser.parse_args()

    # Sanitizer CLI flag
    if args.sanitize_image:
        success = handle_sanitize_image(args.sanitize_image)
        sys.exit(0 if success else 1)

    # Bootstrap virtual environment automatically if not already running in one
    if not args.skip_bootstrap and not args.dry_run:
        ensure_environment(project_root=PROJECT_ROOT, dry_run=args.dry_run)

    print_banner()
    set_last_detected_imei(None)

    # Create release image CLI flag
    if args.create_release:
        if args.board:
            dev = get_device_by_id(args.board)
            if not dev:
                print(f"[-] Unknown board: '{args.board}'. Currently supporting: {supported_quoted}, or 'custom'.", file=sys.stderr)
                sys.exit(1)
        else:
            dev = show_board_menu(include_release=False)
            if dev is None:
                sys.exit(0)
        success = handle_create_release_image(dev, dry_run=args.dry_run)
        sys.exit(0 if success else 1)

    # Network scanner CLI flag
    if args.find:
        print("\n[*] Scanning network interfaces for connected OpenStick device...")
        result = network.find_stick_device(dry_run=args.dry_run)
        if result:
            ip, banner = result
            imei = network.get_stick_imei(ip, wait_seconds=4, dry_run=args.dry_run)
            network.print_discovery_summary(ip=ip, banner=banner, imei=imei)
        else:
            network.print_discovery_summary(ip=None)
        return

    # Step 1: Board Selection
    if args.custom_image and not args.board:
        device = CUSTOM_DEVICE
    elif args.board:
        device = get_device_by_id(args.board)
        if not device:
            print(f"[-] Unknown board: '{args.board}'. Currently supporting: {supported_quoted}, or 'custom'.", file=sys.stderr)
            sys.exit(1)
    else:
        device = show_board_menu()
        if device is None:
            sys.exit(0)
        if device.id == "__create_release__":
            print("\n[*] Select the target board label for the release image:")
            target = show_board_menu(include_release=False)
            if target is None:
                sys.exit(0)
            success = handle_create_release_image(target, dry_run=args.dry_run)
            sys.exit(0 if success else 1)

    show_device_info(device)

    # Step 2: Stock Partition Backup
    backup_dir: Optional[Path] = None
    do_backup = prompt_backup_partitions()
    if do_backup:
        backup_ok, backup_dir = handle_partition_backup(device, dry_run=args.dry_run)
        if not backup_ok or backup_dir is None:
            print("\n" + "!" * 65, file=sys.stderr)
            print(" [!] Backup failed or did not verify. Aborting before any flash or", file=sys.stderr)
            print("     calibration reuse, so unique IMEI/RF calibration cannot be lost.", file=sys.stderr)
            print("!" * 65 + "\n", file=sys.stderr)
            print("    No changes were made to the device. Re-run and take a verified backup first.")
            sys.exit(1)
        print("[+] Backup finished successfully!")
    else:
        print("\n[*] Skipping partition backup at user request.")
        calibration_dir = (PROJECT_ROOT / ".cache" / "dry_run_calibration") if args.dry_run else (PROJECT_ROOT / "calibration")
        if edl.has_valid_calibration(calibration_dir, device.critical_partitions):
            print(f"[+] Found existing calibration partitions in: {calibration_dir.resolve()}")
            print("[!] They hold one stick's IMEI and radio data.")
            if not args.dry_run and not confirm("Are they from this stick?"):
                print("[-] Nothing was changed. Run again and take a backup of this stick.")
                sys.exit(1)
        else:
            latest_backup = edl.find_latest_valid_backup(PROJECT_ROOT, device.id)
            if latest_backup:
                print(f"[+] Found existing backup in: {latest_backup.name}")
                if not args.dry_run and not confirm("Is it from this stick?"):
                    print("[-] Nothing was changed. Run again and take a backup of this stick.")
                    sys.exit(1)
                if not edl.extract_partitions_from_raw_image(latest_backup / "full_emmc.bin", calibration_dir):
                    print("[-] Could not extract calibration from that backup. Aborting.", file=sys.stderr)
                    sys.exit(1)
                if not edl.has_valid_calibration(calibration_dir, device.critical_partitions):
                    print("[-] That backup does not contain complete calibration data. Aborting.", file=sys.stderr)
                    sys.exit(1)

    # Step 3: Action Selection (Install Linux vs. Restore Stock Backup vs. Exit)
    action = show_action_menu(device)
    if action == "linux":
        installed = handle_linux_install(
            device,
            dry_run=args.dry_run,
            backup_dir=backup_dir,
            custom_image_path=args.custom_image,
        )
        if not installed:
            sys.exit(1)
    elif action == "stock":
        if not handle_stock_recovery(device, dry_run=args.dry_run):
            sys.exit(1)
    else:
        print("\n[+] Exiting installer. Your backups and calibration files are saved.")
        sys.exit(0)


def _handle_sigterm(_signum, _frame) -> None:
    """Turn SIGTERM into the same clean shutdown path as Ctrl-C."""
    edl.terminate_active_edl_processes()
    raise KeyboardInterrupt


def run_cli() -> int:
    """Run the installer with graceful interrupt handling; return a process exit code."""
    try:
        signal.signal(signal.SIGTERM, _handle_sigterm)
    except (ValueError, OSError, AttributeError):
        pass
    try:
        main()
    except KeyboardInterrupt:
        edl.terminate_active_edl_processes()
        print(
            "\n[!] Cancelled. A flash in progress leaves the stick in EDL mode; power-cycle it and re-run.",
            file=sys.stderr,
        )
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(run_cli())
