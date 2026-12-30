"""Tests for User Interface presentation and menu handlers."""

import io
import sys
import unittest
from unittest.mock import patch

from openstick.ui import (
    print_banner,
    print_disclaimer,
    show_flashing_warning,
    show_board_menu,
    format_size,
    show_action_menu,
    prompt_backup_partitions,
    prompt_custom_image_path,
    show_other_board_message,
    show_post_install_info,
)
from openstick.devices import get_device_by_id, CUSTOM_DEVICE


class TestUI(unittest.TestCase):
    @patch("builtins.input", return_value="1")
    def test_show_board_menu_select_uz801(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "uz801")

    @patch("builtins.input", return_value="2")
    def test_show_board_menu_select_hmuf02(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "hmuf02")

    @patch("builtins.input", return_value="hmuf02")
    def test_show_board_menu_select_hmuf02_by_name(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "hmuf02")

    @patch("builtins.input", return_value="3")
    def test_show_board_menu_select_hmmifib(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "hmmifib")

    @patch("builtins.input", return_value="hm-mifib")
    def test_show_board_menu_select_hmmifib_by_alias(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "hmmifib")

    @patch("builtins.input", return_value="4")
    def test_show_board_menu_select_jz08v51(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "jz08v51")

    @patch("builtins.input", return_value="jz08")
    def test_show_board_menu_select_jz08v51_by_alias(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "jz08v51")

    @patch("builtins.input", return_value="6")
    def test_show_board_menu_select_custom(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "custom")

    @patch("builtins.input", return_value="7")
    def test_show_board_menu_select_create_release(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "__create_release__")

    @patch("builtins.input", return_value="custom")
    def test_show_board_menu_select_custom_by_name(self, _):
        dev = show_board_menu()
        self.assertIsNotNone(dev)
        self.assertEqual(dev.id, "custom")

    def test_show_other_board_message(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            show_other_board_message()
        output = captured.getvalue()
        self.assertIn("https://github.com/Basistiy/openstick-installer/issues", output)
        self.assertIn("BOARD SUPPORT REQUEST", output)
        self.assertIn("UZ801, HMUF02, HMMIFIB, JZ08V51 and UFI003", output)

    def test_format_size(self):
        self.assertEqual(format_size(500), "500 B")
        self.assertEqual(format_size(2048), "2.00 KB")
        self.assertEqual(format_size(10485760), "10.00 MB")
        self.assertEqual(format_size(1073741824), "1.00 GB")

    @patch("builtins.input", return_value="y")
    def test_prompt_backup_partitions_yes(self, _):
        self.assertTrue(prompt_backup_partitions())

    @patch("builtins.input", return_value="n")
    def test_prompt_backup_partitions_no(self, _):
        self.assertFalse(prompt_backup_partitions())

    @patch("builtins.input", return_value="1")
    def test_show_action_menu_linux(self, _):
        dev = get_device_by_id("uz801")
        self.assertEqual(show_action_menu(dev), "linux")

    @patch("builtins.input", return_value="2")
    def test_show_action_menu_stock(self, _):
        dev = get_device_by_id("uz801")
        self.assertEqual(show_action_menu(dev), "stock")

    @patch("builtins.input", return_value="3")
    def test_show_action_menu_exit(self, _):
        dev = get_device_by_id("uz801")
        self.assertEqual(show_action_menu(dev), "exit")

    def test_print_disclaimer(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            print_disclaimer()
        output = captured.getvalue()
        self.assertIn("WARNING & DISCLAIMER", output)
        self.assertIn("risky process", output)
        self.assertIn("NOT responsible", output)
        self.assertIn("outcomes", output)

    def test_show_flashing_warning_linux(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            show_flashing_warning(mode="linux")
        output = captured.getvalue()
        self.assertIn("WARNING: Flashing Linux is a risky process", output)
        self.assertIn("NOT responsible", output)
        self.assertIn("outcomes", output)

    def test_show_flashing_warning_stock(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            show_flashing_warning(mode="stock")
        output = captured.getvalue()
        self.assertIn("WARNING: Flashing firmware is a risky process", output)
        self.assertIn("NOT responsible", output)

    def test_print_banner_includes_disclaimer(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            print_banner()
        output = captured.getvalue()
        self.assertIn("MSM8916 Linux Installer", output)
        self.assertIn("WARNING & DISCLAIMER", output)
        self.assertIn("NOT responsible", output)

    def test_show_action_menu_custom(self):
        captured = io.StringIO()
        with patch("builtins.input", return_value="1"), patch("sys.stdout", captured):
            action = show_action_menu(CUSTOM_DEVICE)
        self.assertEqual(action, "linux")
        self.assertIn("Flashes a custom raw eMMC Linux image", captured.getvalue())

    @patch("builtins.input", return_value="~/my_custom_image.bin")
    def test_prompt_custom_image_path_dry_run(self, _):
        path = prompt_custom_image_path(dry_run=True)
        self.assertEqual(path.name, "my_custom_image.bin")

    @patch("builtins.input", return_value="q")
    def test_prompt_custom_image_path_quit(self, _):
        with self.assertRaises(SystemExit) as cm:
            prompt_custom_image_path(dry_run=False)
        self.assertEqual(cm.exception.code, 0)

    def test_show_post_install_info_hmmifib_shows_lcd_and_battery_tools(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            show_post_install_info("linux", detected_ip="192.168.5.1", detected_imei="868837087737157", device_id="hmmifib")
        output = captured.getvalue()
        self.assertIn("HM-MIFIB Battery & LCD Utilities:", output)
        self.assertIn("battery", output)
        self.assertIn("lcd-show", output)

    def test_show_post_install_info_jz08v51_shows_lcd_and_battery_tools(self):
        captured = io.StringIO()
        with patch("sys.stdout", captured):
            show_post_install_info("linux", detected_ip="192.168.5.1", detected_imei="864894073764061", device_id="jz08v51")
        output = captured.getvalue()
        self.assertIn("JZ08V51 Battery & LCD Utilities:", output)
        self.assertIn("battery", output)
        self.assertIn("lcd-show", output)


if __name__ == "__main__":
    unittest.main()
