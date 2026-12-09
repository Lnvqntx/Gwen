import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gwen import phone, phone_safety

OURS = "R58M123ABC"
HOME_WIFI = "192.168.1.20:37123"
MDNS = (
    "List of discovered mdns services\n"
    f"adb-{OURS}-AbCdEf\t_adb-tls-connect._tcp\t{HOME_WIFI}\n"
    f"adb-{OURS}-AbCdEf\t_adb-tls-pairing._tcp\t192.168.1.20:41000\n"
    "adb-STRANGER1-XyZ123\t_adb-tls-connect._tcp.\t192.168.1.30:5555\n"
)


class FakeAdb:
    """A small stateful stand-in for the adb host binary."""

    def __init__(self):
        self.devices = {}
        self.serialno = {HOME_WIFI: OURS}
        self.mdns = MDNS
        self.mdns_code = 0
        self.connect_reply = None
        self.connect_error = None
        self.connect_state = "device"
        self.calls = []

    def reply(self, stdout, code=0):
        return Mock(returncode=code, stdout=stdout.encode() if isinstance(stdout, str) else stdout, stderr=b"")

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        args, serial = argv[1:], None
        if args[:1] == ["-s"]:
            serial, args = args[1], args[2:]
        if args == ["devices"]:
            return self.reply("List of devices attached\n" + "".join(f"{s}\t{st}\n" for s, st in self.devices.items()))
        if args == ["mdns", "services"]:
            return self.reply(self.mdns, self.mdns_code)
        if args[0] == "connect":
            if self.connect_error:
                raise self.connect_error
            if self.connect_reply is not None:
                return self.reply(self.connect_reply)
            self.devices[args[1]] = self.connect_state
            return self.reply(f"connected to {args[1]}\n")
        if args[0] == "disconnect":
            self.devices.pop(args[1], None)
            return self.reply(f"disconnected {args[1]}\n")
        if self.devices.get(serial) == "unauthorized":
            raise subprocess.CalledProcessError(1, argv, stderr=b"adb: device unauthorized.")
        if args == ["shell", "getprop", "ro.serialno"]:
            return self.reply(self.serialno.get(serial, serial) + "\n")
        if args == ["shell", "dumpsys", "battery"]:
            return self.reply("level: 80\nscale: 100\nstatus: 2\n")
        return self.reply("")

    def commands(self, *head):
        return [call[1:] for call in self.calls if call[1:1 + len(head)] == list(head)]


class WirelessCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.settings = {"ADB_PATH": "/adb"}
        self.enterContext(patch("gwen.phone.dotenv_values", side_effect=lambda *a, **k: dict(self.settings)))
        self.adb = FakeAdb()
        self.enterContext(patch("gwen.phone.subprocess.run", side_effect=self.adb))
        phone_safety.local_panic.clear()
        self.addCleanup(phone_safety.local_panic.clear)
        phone.recovered.clear()
        self.addCleanup(phone.recovered.clear)

    def save(self, serial=OURS, mdns=None):
        phone.save_identity(serial, mdns)

    def identity(self):
        return json.loads(phone.identity_path().read_text())


class WirelessTests(WirelessCase):
    def test_mdns_parsing(self):
        self.assertEqual(phone.parse_mdns(MDNS + "garbage line\nadb-x\t_other._tcp\t1.2.3.4:5\n\n"), [
            (f"adb-{OURS}-AbCdEf", HOME_WIFI), ("adb-STRANGER1-XyZ123", "192.168.1.30:5555"),
        ])
        self.assertEqual(phone.parse_mdns(""), [])

    def test_private_ip_check(self):
        for good, expected in ((HOME_WIFI, HOME_WIFI), ("10.0.0.5:5555", "10.0.0.5:5555"),
                               ("172.31.255.1:1", "172.31.255.1:1")):
            self.assertEqual(phone.private_endpoint(good), expected)
        for bad in ("8.8.8.8:5555", "127.0.0.1:5555", "169.254.1.1:5555", "172.32.0.1:5555", "192.168.1.20:0",
                    "192.168.1.20:65536", "256.1.1.1:5", "[fe80::1]:5555", "192.168.1.20", "192.168.1.20:5:6", None):
            with self.subTest(bad=bad):
                self.assertIsNone(phone.private_endpoint(bad))

    def test_first_connection_stores_identity(self):
        self.adb.devices = {OURS: "device"}
        self.assertEqual(phone.Phone().device(), OURS)
        self.assertEqual(self.identity(), {"serial": OURS, "mdns": None})
        self.assertEqual(os.stat(phone.identity_path()).st_mode & 0o777, 0o600)
        phone.identity_path().unlink()
        self.adb.devices = {HOME_WIFI: "device"}
        self.adb.serialno = {HOME_WIFI: OURS}
        phone.Phone().device()
        self.assertEqual(self.identity(), {"serial": OURS, "mdns": None})
        phone.identity_path().unlink()
        transport = f"adb-{OURS}-AbCdEf._adb-tls-connect._tcp"
        self.adb.devices = {transport: "device"}
        self.assertEqual(phone.Phone().device(), transport)
        self.assertEqual(self.identity(), {"serial": OURS, "mdns": f"adb-{OURS}-AbCdEf"})
        # A later, different phone never replaces the saved one.
        self.adb.devices = {"OTHERPHONE": "device"}
        phone.Phone().device()
        self.assertEqual(self.identity()["serial"], OURS)

    def test_unauthorized_devices_are_not_remembered(self):
        self.adb.devices = {OURS: "unauthorized"}
        with self.assertRaisesRegex(ValueError, "Disable adb authorization timeout"):
            phone.Phone().device()
        self.assertFalse(phone.identity_path().exists())

    def test_reconnects_to_saved_phone_at_its_current_address(self):
        self.save()
        self.adb.devices = {"192.168.1.20:40001": "offline"}  # Stale port from an earlier session.
        self.assertEqual(phone.Phone().device(), HOME_WIFI)
        self.assertEqual(self.adb.commands("connect"), [["connect", HOME_WIFI]])
        self.assertIn(["-s", HOME_WIFI, "shell", "getprop", "ro.serialno"], [c[1:] for c in self.adb.calls])
        self.assertEqual(phone.status(), "Connected over Wi-Fi (wifi). Battery: 80% (charging)")
        self.assertEqual(len(self.adb.commands("connect")), 1)

    def test_reconnect_matches_saved_mdns_name(self):
        self.save("SOMETHINGELSE", f"adb-{OURS}-AbCdEf")
        self.adb.serialno = {HOME_WIFI: "SOMETHINGELSE"}
        self.assertEqual(phone.Phone().device(), HOME_WIFI)

    def test_unknown_devices_are_never_connected(self):
        self.assertRaisesRegex(ValueError, "No authorized", phone.Phone().device)
        self.assertEqual(self.adb.commands("mdns") + self.adb.commands("connect"), [])
        self.save("NOTLISTED")
        self.assertRaisesRegex(ValueError, "could not find your saved phone", phone.Phone().device)
        self.assertEqual(self.adb.commands("connect"), [])

    def test_device_answering_with_another_identity_is_disconnected(self):
        self.save()
        self.adb.serialno = {HOME_WIFI: "IMPOSTOR"}
        with self.assertRaisesRegex(ValueError, "not your phone"):
            phone.Phone().device()
        self.assertEqual(self.adb.commands("disconnect"), [["disconnect", HOME_WIFI]])
        self.assertEqual(self.adb.devices, {})

    def test_public_address_is_refused(self):
        self.save()
        self.adb.mdns = f"adb-{OURS}-AbCdEf\t_adb-tls-connect._tcp\t8.8.8.8:5555\n"
        with self.assertRaisesRegex(ValueError, "different|non-private"):
            phone.Phone().device()
        self.assertEqual(self.adb.commands("connect"), [])

    def test_usb_preferred_when_same_phone_is_on_usb_and_wifi(self):
        self.adb.devices = {HOME_WIFI: "device", OURS: "device"}
        self.adb.serialno = {HOME_WIFI: OURS}
        self.assertEqual(phone.Phone().device(), OURS)
        self.assertEqual(phone.status(), "Connected over USB (usb). Battery: 80% (charging)")
        battery, = [call for call in self.adb.calls if call[-2:] == ["dumpsys", "battery"]][-1:]
        self.assertEqual(battery[:3], ["/adb", "-s", OURS])
        transport = f"adb-{OURS}-AbCdEf._adb-tls-connect._tcp"
        self.adb.devices = {transport: "device", OURS: "device"}
        self.adb.serialno = {transport: OURS}
        self.assertEqual(phone.Phone().device(), OURS)
        self.adb.devices = {HOME_WIFI: "device", "OTHERPHONE": "device"}
        with self.assertRaisesRegex(ValueError, "Multiple Android devices"):
            phone.Phone().device()

    def test_friendly_reconnect_errors(self):
        self.save()
        for reply, expected in (
            (f"failed to connect to '{HOME_WIFI}': Connection refused\n", "Wireless debugging is probably off"),
            (f"failed to connect to '{HOME_WIFI}': No route to host\n", "different network"),
            (f"failed to authenticate to {HOME_WIFI}\n", "Disable adb authorization timeout"),
        ):
            with self.subTest(expected=expected):
                self.adb.connect_reply = reply
                with self.assertRaisesRegex(ValueError, expected):
                    phone.Phone().device()
        self.adb.connect_reply = None
        self.adb.connect_error = subprocess.TimeoutExpired("adb", 15)
        self.assertRaisesRegex(ValueError, "different network", phone.Phone().device)
        self.adb.connect_error = None
        self.adb.mdns_code = 1
        self.assertRaisesRegex(ValueError, "mDNS", phone.Phone().device)
        self.adb.mdns_code = 0
        self.adb.mdns = "List of discovered mdns services\n"
        self.assertRaisesRegex(ValueError, "Wireless debugging is on", phone.Phone().device)

    def test_expired_authorization_after_connect(self):
        self.save()
        self.adb.connect_state = "unauthorized"
        with self.assertRaisesRegex(ValueError, "Disable adb authorization timeout"):
            phone.Phone().device()
        self.assertEqual(self.adb.commands("disconnect"), [["disconnect", HOME_WIFI]])

    def test_no_reconnect_when_panicked_or_disabled(self):
        self.save()
        for setup, serial in (("panic", ""), ("disabled", ""), ("panic", OURS), ("disabled", OURS)):
            with self.subTest(setup=setup, serial=serial):
                self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": serial,
                                 "PHONE_AUTO_RECONNECT": "false" if setup == "disabled" else "true"}
                if setup == "panic":
                    phone_safety.local_panic.set()
                self.assertRaisesRegex(ValueError, "not connected|No authorized", phone.Phone().device)
                phone_safety.local_panic.clear()
        self.assertEqual(self.adb.commands("mdns") + self.adb.commands("connect"), [])
        self.settings = {"ADB_PATH": "/adb", "PHONE_AUTO_RECONNECT": "maybe"}
        self.assertRaisesRegex(ValueError, "PHONE_AUTO_RECONNECT", phone.Phone)

    def test_manual_connect_uses_friendly_errors(self):
        self.adb.connect_reply = f"failed to connect to '{HOME_WIFI}': Connection refused\n"
        with self.assertRaisesRegex(ValueError, "Wireless debugging"):
            phone.phone_connect(HOME_WIFI)
        self.adb.connect_reply = None
        self.assertEqual(phone.phone_connect(HOME_WIFI), "ADB connected to the phone.")


SERVICE = f"adb-{OURS}-AbCdEf._adb-tls-connect._tcp"


class ConfiguredServiceTests(WirelessCase):
    """PHONE_SERIAL set to the phone's adb mDNS service name."""

    def setUp(self):
        super().setUp()
        self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": SERVICE}
        self.adb.serialno[SERVICE] = OURS

    def test_mdns_service_name_is_a_valid_serial_and_used_with_s(self):
        self.assertTrue(phone.SERIAL.fullmatch("adb-c5715b11-IVnyCA._adb-tls-connect._tcp"))
        for listed in (SERVICE, SERVICE + "."):
            with self.subTest(listed=listed):
                self.adb.devices = {listed: "device", "emulator-5554": "device"}
                self.assertEqual(phone.Phone().device(), listed)
                self.assertEqual(phone.connection_mode(listed), "wifi")
        status = phone.status()
        self.assertIn("Wi-Fi (wifi)", status)
        self.assertIn("Battery: 80% (charging)", status)
        self.assertTrue(all(call[1:3] == ["-s", SERVICE + "."] for call in self.adb.calls if "shell" in call))
        for bad in ("adb-x._adb-tls-connect._tcp; reboot", "-s", "a" * 200):
            self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": bad}
            self.assertRaisesRegex(ValueError, "PHONE_SERIAL", phone.Phone)

    def test_missing_service_recovers_once_through_mdns(self):
        self.assertEqual(phone.Phone().device(), HOME_WIFI)
        self.assertEqual(self.adb.commands("mdns"), [["mdns", "services"]])
        self.assertEqual(self.adb.commands("connect"), [["connect", HOME_WIFI]])
        self.assertIn(["-s", HOME_WIFI, "shell", "getprop", "ro.serialno"], [c[1:] for c in self.adb.calls])
        self.assertEqual(self.adb.commands("pair"), [])
        # Later calls reuse the verified endpoint without another mDNS lookup or connect.
        self.assertEqual(phone.Phone().device(), HOME_WIFI)
        self.assertEqual(len(self.adb.commands("mdns")), 1)
        self.assertEqual(len(self.adb.commands("connect")), 1)
        self.assertIn("Wi-Fi (wifi)", phone.status())

    def test_other_advertised_devices_are_never_connected(self):
        self.adb.mdns = "adb-STRANGER1-XyZ123\t_adb-tls-connect._tcp.\t192.168.1.30:5555\n"
        with self.assertRaisesRegex(ValueError, "could not find it on the network"):
            phone.Phone().device()
        self.assertEqual(self.adb.commands("connect"), [])

    def test_mismatching_device_is_refused_and_disconnected(self):
        self.adb.serialno[HOME_WIFI] = "SOMEONE-ELSE"
        with self.assertRaisesRegex(ValueError, "not your phone"):
            phone.Phone().device()
        self.assertEqual(self.adb.commands("disconnect"), [["disconnect", HOME_WIFI]])
        self.assertEqual(phone.recovered, {})
        # A stray Wi-Fi device left connected is never chosen for the configured phone.
        self.adb.devices = {HOME_WIFI: "device", "STRANGER1": "device"}
        self.adb.mdns = "List of discovered mdns services\n"
        self.assertRaisesRegex(ValueError, "could not find", phone.Phone().device)

    def test_public_address_is_refused(self):
        self.adb.mdns = f"adb-{OURS}-AbCdEf\t_adb-tls-connect._tcp\t8.8.8.8:5555\n"
        self.assertRaisesRegex(ValueError, "non-private", phone.Phone().device)
        self.assertEqual(self.adb.commands("connect"), [])

    def test_same_phone_on_usb_and_wifi_never_fails_with_multiple_devices(self):
        self.adb.devices = {OURS: "device", SERVICE: "device"}
        self.assertEqual(phone.Phone().device(), SERVICE)
        # Wi-Fi went away but the cable is in: the USB serial is the same phone.
        self.adb.devices = {OURS: "device", "OTHER123": "device"}
        self.assertEqual(phone.Phone().device(), OURS)
        self.assertEqual(self.adb.commands("mdns"), [])
        # A USB serial configured while only the Wi-Fi transport is up: verified, then used.
        self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": OURS}
        self.adb.devices = {SERVICE: "device", "OTHER123": "device"}
        self.assertEqual(phone.Phone().device(), SERVICE)

    def test_unconfigured_prefers_usb_and_passes_s(self):
        self.settings = {"ADB_PATH": "/adb"}
        self.adb.devices = {SERVICE: "device", OURS: "device"}
        self.assertEqual(phone.Phone().device(), OURS)
        self.assertIn("USB (usb)", phone.status())
        self.assertTrue(all(call[1] == "-s" for call in self.adb.calls if "battery" in call))

    def test_friendly_recovery_errors(self):
        for reply, text in (
            (f"failed to connect to '{HOME_WIFI}': Connection refused\n", "Wireless debugging is probably off"),
            (f"failed to connect to '{HOME_WIFI}': No route to host\n", "different network"),
            (f"failed to authenticate to {HOME_WIFI}\n", "Disable adb authorization timeout"),
        ):
            with self.subTest(text=text):
                self.adb.connect_reply = reply
                self.assertRaisesRegex(ValueError, text, phone.Phone().device)
        self.adb.connect_reply = None
        self.adb.connect_state = "unauthorized"
        self.assertRaisesRegex(ValueError, "Disable adb authorization timeout", phone.Phone().device)
        self.adb.mdns_code = 1
        self.assertRaisesRegex(ValueError, "mDNS", phone.Phone().device)
        self.adb.mdns_code = 0
        self.adb.mdns = "List of discovered mdns services\n"
        self.assertRaisesRegex(ValueError, "Wireless debugging is on", phone.Phone().device)
        self.assertIn("could not find it on the network", phone.status())

    def test_listed_but_offline_or_unauthorized_does_not_trigger_recovery(self):
        for state, text in (("offline", "offline"), ("unauthorized", "Disable adb authorization timeout")):
            with self.subTest(state=state):
                self.adb.devices = {SERVICE: state}
                self.assertRaisesRegex(ValueError, text, phone.Phone().device)
        self.assertEqual(self.adb.commands("mdns"), [])

    def test_unverifiable_service_name_never_connects(self):
        self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": "adb-NoSuffix._adb-tls-connect._tcp"}
        self.adb.mdns = "adb-NoSuffix\t_adb-tls-connect._tcp\t192.168.1.40:5555\n"
        self.assertRaisesRegex(ValueError, "cannot verify", phone.Phone().device)
        self.assertEqual(self.adb.commands("connect"), [])

    def test_configured_private_address_reconnects_through_mdns(self):
        self.settings = {"ADB_PATH": "/adb", "PHONE_SERIAL": HOME_WIFI}
        self.assertEqual(phone.Phone().device(), HOME_WIFI)
        self.assertEqual(self.adb.commands("connect"), [["connect", HOME_WIFI]])

