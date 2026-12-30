"""Tests that a phone, or another stick's modem data, is never used without a yes. Nothing here touches a device."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from openstick import adb, edl, fastboot
from openstick.devices import get_device_by_id

NO_ANSWERS = ("", "n", EOFError())


def quiet():
    stack = contextlib.ExitStack()
    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
    stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
    return stack


class TestReboot(unittest.TestCase):
    def rebooted(self, answer, in_fastboot=(), in_adb=(), platform="msm8916"):
        """Whether anything was sent to a device. After the first scan the user quits."""
        with patch.object(edl, "is_edl_connected", return_value=False), \
                patch.object(edl, "wait_for_edl", return_value=True), \
                patch.object(edl, "warn_if_missing_linux_udev_rules"), \
                patch.object(fastboot, "get_fastboot_devices",
                             return_value=[fastboot.FastbootDevice(serial=s, state="fastboot") for s in in_fastboot]), \
                patch.object(fastboot, "is_fastboot_usb_connected", return_value=False), \
                patch.object(fastboot, "reboot_to_edl", return_value=True) as by_fastboot, \
                patch.object(adb, "get_adb_devices",
                             return_value=[adb.AdbDevice(serial=s, state="device") for s in in_adb]), \
                patch.object(adb, "get_platform", return_value=platform), \
                patch.object(adb, "get_device_imei", return_value="860123456789014"), \
                patch.object(adb, "prepare_root") as root, \
                patch.object(adb, "reboot_to_edl") as by_adb, \
                patch("openstick.network.find_stick_device", return_value=None), \
                patch("builtins.input", side_effect=[answer, "q", "q", "q"]), quiet():
            with contextlib.suppress(SystemExit, StopIteration, EOFError):
                main.ensure_device_in_edl(get_device_by_id("ufi003"))
            return by_fastboot.called or by_adb.called or root.called

    def test_fastboot_device_needs_a_yes(self):
        for answer in NO_ANSWERS:
            self.assertFalse(self.rebooted(answer, in_fastboot=["a"]), repr(answer))
        self.assertTrue(self.rebooted("y", in_fastboot=["a"]))

    def test_adb_device_needs_a_yes(self):
        for answer in NO_ANSWERS:
            self.assertFalse(self.rebooted(answer, in_adb=["a"]), repr(answer))
        self.assertTrue(self.rebooted("y", in_adb=["a"]))

    def test_other_chipset_is_never_used(self):
        self.assertFalse(self.rebooted("y", in_adb=["a"], platform="sm8550"))
        self.assertFalse(self.rebooted("y", in_adb=["a"], platform=""))

    def test_several_devices_stop_it(self):
        self.assertFalse(self.rebooted("y", in_fastboot=["a", "b"]))
        self.assertFalse(self.rebooted("y", in_adb=["a", "b"]))


class TestStockRestore(unittest.TestCase):
    def test_backup_needs_a_yes(self):
        for answer in (*NO_ANSWERS, "y"):
            with patch.object(edl, "resolve_loader", return_value=Path("loader")), \
                    patch.object(edl, "find_latest_valid_backup", return_value=main.PROJECT_ROOT / "backups" / "ufi003_old"), \
                    patch.object(main, "ensure_device_in_edl", return_value=True), \
                    patch.object(edl, "flash_raw_emmc_via_edl", return_value=True) as flash, \
                    patch("builtins.input", side_effect=[answer]), quiet():
                main.handle_stock_recovery(get_device_by_id("ufi003"))
            self.assertEqual(flash.called, answer == "y", repr(answer))


class TestSkippedBackup(unittest.TestCase):
    """Without a new backup, modem data already on the computer is used, and may be another stick's."""

    def installed(self, answer, has_calibration):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(main, "PROJECT_ROOT", Path(tmp)), \
                patch("sys.argv", ["main.py", "--board", "ufi003", "--skip-bootstrap"]), \
                patch.object(main, "prompt_backup_partitions", return_value=False), \
                patch.object(main, "show_action_menu", return_value="linux"), \
                patch.object(edl, "has_valid_calibration", side_effect=[has_calibration, True]), \
                patch.object(edl, "find_latest_valid_backup", return_value=Path(tmp) / "ufi003_old"), \
                patch.object(edl, "extract_partitions_from_raw_image", return_value=True) as extract, \
                patch.object(main, "handle_linux_install", return_value=True) as install, \
                patch("sys.stdin", io.StringIO()), \
                patch("builtins.input", side_effect=[answer]), quiet():
            with contextlib.suppress(SystemExit):
                main.main()
            self.assertEqual(extract.called, install.called and not has_calibration)
            return install.called

    def test_modem_data_on_the_computer_needs_a_yes(self):
        for has_calibration in (True, False):
            for answer in NO_ANSWERS:
                self.assertFalse(self.installed(answer, has_calibration), (answer, has_calibration))
            self.assertTrue(self.installed("y", has_calibration), has_calibration)

    def test_failed_install_exits_with_1(self):
        with patch("sys.argv", ["main.py", "--board", "ufi003", "--skip-bootstrap"]), \
                patch.object(main, "prompt_backup_partitions", return_value=True), \
                patch.object(main, "handle_partition_backup", return_value=(True, Path("backup"))), \
                patch.object(main, "show_action_menu", return_value="linux"), \
                patch.object(main, "handle_linux_install", return_value=False), \
                patch("sys.stdin", io.StringIO()), quiet(), self.assertRaises(SystemExit) as stopped:
            main.main()
        self.assertEqual(stopped.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
