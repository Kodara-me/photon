import sys
import tempfile
import unittest
from pathlib import Path

from photon import gigabyte_rgb


@unittest.skipIf(sys.platform == "win32", "sysfs is Linux-only")
class UsbRecoveryTests(unittest.TestCase):
    """Runs the recovery against a fake sysfs whose port reacts to its switch."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.usb = root / "usb"
        self.dmi = root / "dmi"
        self.dmi.mkdir()
        (self.dmi / "board_name").write_text("Z790 AORUS ELITE AX\n")
        self.port = root / "usb1-port13"
        self.port.mkdir()
        self.switch = self.port / "disable"
        self.switch.write_text("untouched")
        self.device = self._device("1-13", "048d", "5702", "")
        (self.device / "port").symlink_to(self.port)
        self._device("1-6", "046d", "c339", "")  # another device is never a target
        (self.usb / "1-13:1.0").mkdir()
        self.history = []
        self.off_periods = 0
        self.recovers_after = None

    def _device(self, name, vendor, product, configuration):
        device = self.usb / name
        device.mkdir(parents=True)
        (device / "idVendor").write_text(vendor + "\n")
        (device / "idProduct").write_text(product + "\n")
        (device / "bConfigurationValue").write_text(configuration + "\n")
        return device

    def _sleep(self, seconds):
        self.history.append((self.switch.read_text(), seconds))
        if self.switch.read_text() == "1":
            self.off_periods += 1
            if self.off_periods == self.recovers_after:
                (self.device / "bConfigurationValue").write_text("1\n")

    def recover(self):
        gigabyte_rgb.recover_controller(self.usb, self.dmi, self._sleep)

    def test_a_configured_controller_is_never_touched(self):
        (self.device / "bConfigurationValue").write_text("1\n")
        self.recover()
        self.assertEqual(self.history, [])
        self.assertEqual(self.switch.read_text(), "untouched")

    def test_an_absent_controller_does_nothing(self):
        (self.device / "idProduct").write_text("5711\n")
        self.recover()
        self.assertEqual(self.switch.read_text(), "untouched")

    def test_another_board_is_never_touched(self):
        (self.dmi / "board_name").write_text("OTHER\n")
        self.recover()
        self.assertEqual(self.switch.read_text(), "untouched")

    def test_an_enumeration_that_ends_by_itself_is_left_alone(self):
        def sleep(_seconds):
            (self.device / "bConfigurationValue").write_text("1\n")

        gigabyte_rgb.recover_controller(self.usb, self.dmi, sleep)
        self.assertEqual(self.switch.read_text(), "untouched")

    def test_the_port_is_turned_off_then_on_once(self):
        self.recovers_after = 1
        with self.assertLogs("photon.gigabyte_rgb", "WARNING") as logs:
            self.recover()
        self.assertEqual(self.history, [("untouched", 6.0), ("1", 2.0), ("0", 6.0)])
        self.assertEqual(len(logs.output), 1)

    def test_the_attempts_are_bounded(self):
        with self.assertLogs("photon.gigabyte_rgb", "WARNING") as logs:
            self.recover()
        self.assertEqual(self.off_periods, 2)
        self.assertEqual(self.switch.read_text(), "0")
        self.assertIn("cut its power", logs.output[-1])

    def test_the_port_is_turned_on_again_when_interrupted(self):
        def sleep(_seconds):
            if self.switch.read_text() == "1":
                raise KeyboardInterrupt

        with self.assertLogs("photon.gigabyte_rgb", "WARNING"), self.assertRaises(KeyboardInterrupt):
            gigabyte_rgb.recover_controller(self.usb, self.dmi, sleep)
        self.assertEqual(self.switch.read_text(), "0")

    def test_a_port_without_a_switch_is_reported(self):
        (self.device / "port").unlink()
        with self.assertLogs("photon.gigabyte_rgb", "WARNING") as logs:
            self.recover()
        self.assertIn("could not restart", logs.output[-1])


if __name__ == "__main__":
    unittest.main()
