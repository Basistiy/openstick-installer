"""Integration tests for main CLI workflows."""

import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import (
    main,
    handle_sanitize_image,
    ensure_device_in_edl,
    handle_partition_backup,
    handle_linux_install,
    backfill_backup_imei,
    get_last_detected_imei,
    set_last_detected_imei,
)
from openstick import __version__
from openstick.devices import get_device_by_id
from openstick.fastboot import FastbootDevice
from openstick.adb import AdbDevice
from openstick.edl import create_synthetic_raw_image, parse_gpt_from_raw_image


class TestMain(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @patch("sys.argv", ["main.py", "--version"])
    def test_main_version_cli(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured), self.assertRaises(SystemExit) as cm:
            main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn(f"OpenStick Installer v{__version__}", output)

    def test_sanitize_image_cli(self):
        image_path = self.test_dir / "full_emmc.bin"
        create_synthetic_raw_image(image_path)

        # Run sanitizer handler
        success = handle_sanitize_image(str(image_path))
        self.assertTrue(success)

        # Verify partitions were sanitized
        gpt = parse_gpt_from_raw_image(image_path)
        with open(image_path, "rb") as f:
            f.seek(gpt["modemst1"]["byte_offset"])
            self.assertEqual(f.read(gpt["modemst1"]["byte_size"]), b"\x00" * gpt["modemst1"]["byte_size"])

    @patch("sys.argv", ["main.py", "--find", "--dry-run"])
    def test_main_find_dry_run(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("OPENSTICK DEVICE DETECTED & VERIFIED", output)
        self.assertIn("192.168.5.1", output)
        self.assertIn("Modem IMEI:  860123456789014", output)

    @patch("sys.argv", ["main.py", "--board", "uz801", "--dry-run"])
    @patch("builtins.input", side_effect=["y", "1"])
    def test_main_board_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("UZ801 (4G LTE USB Modem Dongle)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("INSTALLING OPENSTICK LINUX", output)

    @patch("sys.argv", ["main.py", "--board", "hmuf02", "--dry-run"])
    @patch("builtins.input", side_effect=["y", "1"])
    def test_main_hmuf02_board_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("HMUF02 (4G LTE USB Modem Dongle)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) FOR HMUF02", output)

    @patch("sys.argv", ["main.py", "--board", "hmmifib", "--dry-run"])
    @patch("builtins.input", side_effect=["y", "1"])
    def test_main_hmmifib_board_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("HM-MIFIB (4G LTE Mobile Wi-Fi Router)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) FOR HM-MIFIB", output)
        self.assertIn("HM-MIFIB Battery & LCD Utilities:", output)

    @patch("sys.argv", ["main.py", "--board", "jz08v51", "--dry-run"])
    @patch("builtins.input", side_effect=["y", "1"])
    def test_main_jz08v51_board_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("JZ08V51 (4G LTE Mobile Wi-Fi Router)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) FOR JZ08V51", output)
        self.assertIn("JZ08V51 Battery & LCD Utilities:", output)

    @patch("sys.argv", ["main.py", "--dry-run"])
    @patch("builtins.input", side_effect=["6", "y", "1", "/mock/custom_image.bin"])
    def test_main_custom_board_interactive_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("Custom Image (MSM8916)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("CUSTOM LINUX IMAGE SPECIFICATION", output)
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) CUSTOM LINUX IMAGE", output)

    @patch("sys.argv", ["main.py", "--custom-image", "/mock/custom_image.bin", "--dry-run"])
    @patch("builtins.input", side_effect=["y", "1"])
    def test_main_custom_image_cli_flow_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            main()
        output = captured.getvalue()
        self.assertIn("Custom Image (MSM8916)", output)
        self.assertIn("BACKUP VERIFICATION SUMMARY", output)
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) CUSTOM LINUX IMAGE", output)

    @patch("sys.argv", ["main.py", "--board", "uz801", "--create-release", "--dry-run"])
    def test_main_create_release_dry_run(self):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn("CREATING SANITIZED RELEASE IMAGE", output)
        self.assertIn("RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY", output)

    @patch("sys.argv", ["main.py", "--board", "hmuf02", "--create-release", "--dry-run"])
    def test_main_hmuf02_create_release_dry_run(self):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn("CREATING SANITIZED RELEASE IMAGE FOR HMUF02", output)
        self.assertIn("openstick-hmuf02-linux.zip", output)
        self.assertIn("RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY", output)

    @patch("sys.argv", ["main.py", "--board", "hmmifib", "--create-release", "--dry-run"])
    def test_main_hmmifib_create_release_dry_run(self):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn("CREATING SANITIZED RELEASE IMAGE FOR HM-MIFIB", output)
        self.assertIn("openstick-hmmifib-linux.zip", output)
        self.assertIn("RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY", output)

    @patch("sys.argv", ["main.py", "--board", "jz08v51", "--create-release", "--dry-run"])
    def test_main_jz08v51_create_release_dry_run(self):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn("CREATING SANITIZED RELEASE IMAGE FOR JZ08V51", output)
        self.assertIn("openstick-jz08v51-linux.zip", output)
        self.assertIn("RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY", output)

    @patch("sys.argv", ["main.py", "--dry-run"])
    @patch("builtins.input", side_effect=["7", "4"])
    def test_main_interactive_create_release_from_main_menu_dry_run(self, mock_input):
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
            with self.assertRaises(SystemExit) as cm:
                main()
        self.assertEqual(cm.exception.code, 0)
        output = captured.getvalue()
        self.assertIn("CREATING SANITIZED RELEASE IMAGE FOR JZ08V51", output)
        self.assertIn("openstick-jz08v51-linux.zip", output)
        self.assertIn("RELEASE IMAGE GENERATION COMPLETED SUCCESSFULLY", output)

    @patch("openstick.edl.is_edl_connected", return_value=False)
    @patch("openstick.fastboot.get_fastboot_devices")
    @patch("openstick.fastboot.reboot_to_edl", return_value=True)
    @patch("openstick.edl.wait_for_edl", return_value=True)
    def test_ensure_device_in_edl_via_fastboot(self, mock_wait_edl, mock_fb_reboot, mock_get_fb, _):
        mock_get_fb.return_value = [FastbootDevice(serial="162ad01f", state="fastboot")]
        device = get_device_by_id("uz801")
        with patch("builtins.input", return_value="y"):
            self.assertTrue(ensure_device_in_edl(device, dry_run=False))
        mock_fb_reboot.assert_called_once_with("162ad01f", dry_run=False)

    @patch("openstick.edl.is_edl_connected", return_value=False)
    @patch("openstick.fastboot.get_fastboot_devices", return_value=[])
    @patch("openstick.adb.get_platform", new=lambda serial: "msm8916")
    @patch("builtins.input", new=lambda _: "y")
    @patch("openstick.adb.get_adb_devices")
    @patch("openstick.adb.get_device_imei", return_value=None)
    @patch("openstick.adb.prepare_root")
    @patch("openstick.adb.reboot_to_edl")
    @patch("openstick.fastboot.wait_for_device")
    @patch("openstick.fastboot.reboot_to_edl", return_value=True)
    @patch("openstick.edl.wait_for_edl", side_effect=[False, True])
    def test_ensure_device_in_edl_via_adb_fastboot_chain(
        self,
        mock_wait_edl,
        mock_fb_reboot,
        mock_wait_fb,
        mock_adb_reboot,
        mock_root,
        mock_get_imei,
        mock_adb_devs,
        mock_fb_devs,
        mock_is_edl,
    ):
        mock_adb_devs.return_value = [AdbDevice(serial="adb_serial", state="device")]
        mock_wait_fb.return_value = FastbootDevice(serial="fb_serial", state="fastboot")
        device = get_device_by_id("uz801")
        self.assertTrue(ensure_device_in_edl(device, dry_run=False))
        mock_adb_reboot.assert_called_once()
        mock_fb_reboot.assert_called_once_with("fb_serial", dry_run=False)

    @patch("openstick.edl.is_edl_connected", return_value=False)
    @patch("openstick.fastboot.get_fastboot_devices", return_value=[])
    @patch("openstick.adb.get_adb_devices", return_value=[])
    @patch("openstick.network.find_stick_device")
    @patch("openstick.network.get_stick_imei", return_value="867530901234565")
    @patch("openstick.network.reboot_stick_to_bootloader", return_value=True)
    @patch("openstick.fastboot.wait_for_device")
    @patch("openstick.fastboot.reboot_to_edl", return_value=True)
    @patch("openstick.edl.wait_for_edl", return_value=True)
    def test_ensure_device_in_edl_via_linux_ssh(
        self,
        mock_wait_edl,
        mock_fb_reboot,
        mock_wait_fb,
        mock_ssh_reboot,
        mock_get_stick_imei,
        mock_find,
        mock_adb_devs,
        mock_fb_devs,
        mock_is_edl,
    ):
        mock_find.return_value = ("192.168.5.1", "SSH-2.0-OpenSSH")
        mock_wait_fb.return_value = FastbootDevice(serial="fb_from_ssh", state="fastboot")
        set_last_detected_imei(None)
        device = get_device_by_id("uz801")
        self.assertTrue(ensure_device_in_edl(device, dry_run=False))
        mock_get_stick_imei.assert_called_once_with("192.168.5.1", wait_seconds=4, dry_run=False)
        self.assertEqual(get_last_detected_imei(), "867530901234565")
        mock_ssh_reboot.assert_called_once_with("192.168.5.1", dry_run=False)
        mock_fb_reboot.assert_called_once_with("fb_from_ssh", dry_run=False)

    def test_handle_partition_backup_creates_imei_folder_and_metadata(self):
        device = get_device_by_id("uz801")
        with patch("main.PROJECT_ROOT", self.test_dir):
            success, backup_dir = handle_partition_backup(
                device,
                dry_run=True,
                detected_imei="860123456789014",
            )
            self.assertTrue(success)
            self.assertIsNotNone(backup_dir)
            self.assertTrue(backup_dir.name.startswith("uz801_"))
            self.assertTrue(backup_dir.name.endswith("_860123456789014"))

            # Verify backup_info.json sidecar was created
            info_file = backup_dir / "backup_info.json"
            self.assertTrue(info_file.exists())
            import json
            data = json.loads(info_file.read_text())
            self.assertEqual(data["imei"], "860123456789014")
            self.assertEqual(data["device_id"], "uz801")

    @patch("openstick.edl.is_edl_connected", return_value=False)
    @patch("openstick.fastboot.get_fastboot_devices", return_value=[])
    @patch("openstick.adb.get_platform", new=lambda serial: "msm8916")
    @patch("builtins.input", new=lambda _: "y")
    @patch("openstick.adb.get_adb_devices")
    @patch("openstick.adb.prepare_root")
    @patch("openstick.adb.get_device_imei", return_value="867530901234565")
    @patch("openstick.adb.reboot_to_edl")
    @patch("openstick.edl.wait_for_edl", return_value=True)
    def test_ensure_device_in_edl_captures_adb_imei(
        self, mock_wait_edl, mock_adb_reboot, mock_get_imei, mock_root, mock_adb_devs, mock_fb_devs, mock_is_edl
    ):
        mock_adb_devs.return_value = [AdbDevice(serial="adb_serial", state="device")]
        set_last_detected_imei(None)
        device = get_device_by_id("uz801")
        self.assertTrue(ensure_device_in_edl(device, dry_run=False))
        mock_get_imei.assert_called_once_with("adb_serial", dry_run=False)
        self.assertEqual(get_last_detected_imei(), "867530901234565")

    @patch("openstick.edl.is_edl_connected", return_value=False)
    @patch("openstick.fastboot.get_fastboot_devices", return_value=[])
    @patch("openstick.adb.get_platform", new=lambda serial: "msm8916")
    @patch("builtins.input", new=lambda _: "y")
    @patch("openstick.adb.get_adb_devices")
    @patch("openstick.adb.prepare_root")
    @patch("openstick.adb.get_device_imei", side_effect=[None, "867530901234565"])
    @patch("openstick.adb.reboot_to_edl")
    @patch("openstick.edl.wait_for_edl", return_value=True)
    def test_ensure_device_in_edl_retries_adb_imei_after_prepare_root(
        self, mock_wait_edl, mock_adb_reboot, mock_get_imei, mock_root, mock_adb_devs, mock_fb_devs, mock_is_edl
    ):
        mock_adb_devs.return_value = [AdbDevice(serial="hmuf_serial", state="device")]
        set_last_detected_imei(None)
        device = get_device_by_id("uz801")
        self.assertTrue(ensure_device_in_edl(device, dry_run=False))
        self.assertEqual(mock_get_imei.call_count, 2)
        mock_root.assert_called_once_with("hmuf_serial")
        self.assertEqual(get_last_detected_imei(), "867530901234565")

    def test_backfill_backup_imei_updates_metadata_and_renames_folder(self):
        backup_dir = self.test_dir / "backups" / "uz801_20261102_130237"
        backup_dir.mkdir(parents=True)
        info_file = backup_dir / "backup_info.json"
        info_file.write_text(json.dumps({
            "device_id": "uz801",
            "timestamp": "20261102_130237",
            "imei": None,
        }, indent=2))

        updated_dir = backfill_backup_imei(backup_dir, "867530901234565")
        self.assertIsNotNone(updated_dir)
        self.assertEqual(updated_dir.name, "uz801_20261102_130237_867530901234565")
        self.assertTrue(updated_dir.exists())
        self.assertFalse(backup_dir.exists())

        updated_info = json.loads((updated_dir / "backup_info.json").read_text())
        self.assertEqual(updated_info["imei"], "867530901234565")

        # Must never overwrite an already-populated valid IMEI
        unchanged = backfill_backup_imei(updated_dir, "860123456789014")
        self.assertEqual(unchanged, updated_dir)
        self.assertEqual(
            json.loads((updated_dir / "backup_info.json").read_text())["imei"],
            "867530901234565",
        )

    def _prepare_mock_install_workspace(self, modemst1_tag: bytes = b"STICK_A_MODEMST1"):
        """Set up synthetic calibration, loader, extracted release image, and unlabeled backup."""
        calib_dir = self.test_dir / "calibration"
        calib_dir.mkdir(parents=True, exist_ok=True)
        for part in ("modemst1", "modemst2", "fsg", "fsc", "persist", "sec"):
            content = modemst1_tag if part == "modemst1" else f"DATA_{part}".encode("ascii")
            (calib_dir / f"{part}.bin").write_bytes(content)

        extracted_dir = self.test_dir / "extracted_release"
        extracted_dir.mkdir(parents=True, exist_ok=True)
        raw_img = extracted_dir / "full_emmc.bin"
        create_synthetic_raw_image(raw_img)

        backup_dir = self.test_dir / "backups" / "uz801_20261102_130237"
        (backup_dir / "calibration").mkdir(parents=True, exist_ok=True)
        create_synthetic_raw_image(backup_dir / "full_emmc.bin")
        for part in ("modemst1", "modemst2", "fsg", "fsc", "persist", "sec"):
            content = modemst1_tag if part == "modemst1" else f"DATA_{part}".encode("ascii")
            (backup_dir / "calibration" / f"{part}.bin").write_bytes(content)
        (backup_dir / "backup_info.json").write_text(json.dumps({
            "device_id": "uz801",
            "timestamp": "20261102_130237",
            "imei": None,
        }))

        loader_path = self.test_dir / "prog_emmc_firehose_8916.mbn"
        loader_path.write_bytes(b"LOADER")
        return calib_dir, extracted_dir, backup_dir, loader_path

    def test_handle_linux_install_queries_ssh_imei_and_backfills_reset_pin_backup(self):
        _, extracted_dir, backup_dir, loader_path = self._prepare_mock_install_workspace()
        device = get_device_by_id("uz801")
        set_last_detected_imei(None)

        release_payload = {
            "tag_name": "v0.0.2",
            "assets": [{"name": "openstick-uz801-linux.zip", "browser_download_url": "mock://", "size": 100}],
        }
        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.releases.get_latest_release", return_value=release_payload), \
             patch("openstick.releases.download_and_extract_asset", return_value=(True, extracted_dir)), \
             patch("openstick.edl.is_edl_connected", return_value=True), \
             patch("openstick.edl.flash_raw_emmc_via_edl", return_value=True), \
             patch("openstick.network.wait_for_debian_boot", return_value="192.168.5.1"), \
             patch("openstick.network.ensure_stick_led_test"), \
             patch("openstick.network.get_stick_imei", return_value="867530901234565") as mock_ssh_imei, \
             patch("sys.stdout", captured):
            ok = handle_linux_install(device, dry_run=False, backup_dir=backup_dir)

        self.assertTrue(ok)
        mock_ssh_imei.assert_called_once_with("192.168.5.1", wait_seconds=16, dry_run=False)
        renamed_dir = self.test_dir / "backups" / "uz801_20261102_130237_867530901234565"
        self.assertTrue(renamed_dir.is_dir())
        info = json.loads((renamed_dir / "backup_info.json").read_text())
        self.assertEqual(info["imei"], "867530901234565")
        self.assertIn("Modem IMEI: 867530901234565", captured.getvalue())

    def test_handle_linux_install_cross_run_backfill_requires_matching_calibration(self):
        calib_dir, extracted_dir, backup_dir, loader_path = self._prepare_mock_install_workspace(
            modemst1_tag=b"STICK_A_MODEMST1"
        )
        # Overwrite active calibration modemst1.bin to simulate a different physical stick
        (calib_dir / "modemst1.bin").write_bytes(b"DIFFERENT_STICK_B_MODEMST1")

        device = get_device_by_id("uz801")
        set_last_detected_imei(None)
        release_payload = {
            "tag_name": "v0.0.2",
            "assets": [{"name": "openstick-uz801-linux.zip", "browser_download_url": "mock://", "size": 100}],
        }
        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.releases.get_latest_release", return_value=release_payload), \
             patch("openstick.releases.download_and_extract_asset", return_value=(True, extracted_dir)), \
             patch("openstick.edl.is_edl_connected", return_value=True), \
             patch("openstick.edl.flash_raw_emmc_via_edl", return_value=True), \
             patch("openstick.network.wait_for_debian_boot", return_value="192.168.5.1"), \
             patch("openstick.network.ensure_stick_led_test"), \
             patch("openstick.network.get_stick_imei", return_value="867530901234565"), \
             patch("sys.stdout", io.StringIO()):
            ok = handle_linux_install(device, dry_run=False, backup_dir=None)

        self.assertTrue(ok)
        # Backup from Stick A must remain untouched when Stick B is flashed
        self.assertTrue(backup_dir.is_dir())
        self.assertIsNone(json.loads((backup_dir / "backup_info.json").read_text())["imei"])

    def test_handle_linux_install_hmuf02_rejects_uz801_only_release_and_supports_local_dist_fallback(self):
        import zipfile
        _, extracted_dir, _, loader_path = self._prepare_mock_install_workspace()
        device = get_device_by_id("hmuf02")
        release_uz801_only = {
            "tag_name": "v0.0.2",
            "assets": [
                {"name": "openstick-installer.zip", "browser_download_url": "mock://", "size": 100},
                {"name": "openstick-uz801-linux.zip", "browser_download_url": "mock://", "size": 100},
            ],
        }

        # 1. Without local dist/openstick-hmuf02-linux.zip, must refuse rather than flashing UZ801 image
        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.releases.get_latest_release", return_value=release_uz801_only), \
             patch("sys.stdout", io.StringIO()), \
             patch("sys.stderr", io.StringIO()):
            self.assertFalse(handle_linux_install(device, dry_run=False))

        # 2. With local dist/openstick-hmuf02-linux.zip present, must extract and flash HMUF02 image
        dist_dir = self.test_dir / "dist"
        dist_dir.mkdir(parents=True, exist_ok=True)
        local_zip = dist_dir / "openstick-hmuf02-linux.zip"
        with zipfile.ZipFile(local_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(extracted_dir / "full_emmc.bin", arcname="full_emmc.bin")

        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.releases.get_latest_release", return_value=release_uz801_only), \
             patch("openstick.edl.is_edl_connected", return_value=True), \
             patch("openstick.edl.flash_raw_emmc_via_edl", return_value=True) as mock_flash, \
             patch("openstick.network.wait_for_debian_boot", return_value="192.168.5.1"), \
             patch("openstick.network.ensure_stick_led_test", return_value=True), \
             patch("openstick.network.get_stick_imei", return_value="868367079149880"), \
             patch("sys.stdout", io.StringIO()):
            self.assertTrue(handle_linux_install(device, dry_run=False))
            mock_flash.assert_called_once()

    def test_shared_identity_warning_only_after_ufi003_flash(self):
        for board, expected in (("ufi003", True), ("uz801", False)):
            captured = io.StringIO()
            with patch("main.PROJECT_ROOT", self.test_dir), patch("sys.stdout", captured):
                self.assertTrue(handle_linux_install(get_device_by_id(board), dry_run=True))
            self.assertEqual("systemd-machine-id-setup" in captured.getvalue(), expected)

    def test_handle_linux_install_custom_image_bin(self):
        calib_dir, _, _, loader_path = self._prepare_mock_install_workspace()
        custom_bin = self.test_dir / "my_custom_os.bin"
        create_synthetic_raw_image(custom_bin)

        from openstick.devices import CUSTOM_DEVICE

        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.ui.prompt_custom_image_path", return_value=custom_bin) as mock_prompt, \
             patch("openstick.edl.is_edl_connected", return_value=True), \
             patch("openstick.edl.flash_raw_emmc_via_edl", return_value=True) as mock_flash, \
             patch("openstick.network.wait_for_debian_boot", return_value="192.168.5.1"), \
             patch("openstick.network.ensure_stick_led_test", return_value=True), \
             patch("openstick.network.get_stick_imei", return_value="868367079149880"), \
             patch("sys.stdout", captured):
            ok = handle_linux_install(CUSTOM_DEVICE, dry_run=False)

        self.assertTrue(ok)
        mock_prompt.assert_called_once()
        mock_flash.assert_called_once()
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) CUSTOM LINUX IMAGE", captured.getvalue())

    def test_handle_linux_install_custom_image_zip(self):
        import zipfile
        calib_dir, _, _, loader_path = self._prepare_mock_install_workspace()
        custom_bin = self.test_dir / "full_emmc.bin"
        create_synthetic_raw_image(custom_bin)
        custom_zip = self.test_dir / "custom_firmware.zip"
        with zipfile.ZipFile(custom_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(custom_bin, arcname="full_emmc.bin")

        from openstick.devices import CUSTOM_DEVICE

        captured = io.StringIO()
        with patch("main.PROJECT_ROOT", self.test_dir), \
             patch("openstick.edl.resolve_loader", return_value=loader_path), \
             patch("openstick.edl.is_edl_connected", return_value=True), \
             patch("openstick.edl.flash_raw_emmc_via_edl", return_value=True) as mock_flash, \
             patch("openstick.network.wait_for_debian_boot", return_value="192.168.5.1"), \
             patch("openstick.network.ensure_stick_led_test", return_value=True), \
             patch("openstick.network.get_stick_imei", return_value="868367079149880"), \
             patch("sys.stdout", captured):
            ok = handle_linux_install(CUSTOM_DEVICE, dry_run=False, custom_image_path=str(custom_zip))

        self.assertTrue(ok)
        mock_flash.assert_called_once()
        self.assertIn("INSTALLING OPENSTICK LINUX (DEBIAN) CUSTOM LINUX IMAGE", captured.getvalue())

if __name__ == "__main__":
    unittest.main()
